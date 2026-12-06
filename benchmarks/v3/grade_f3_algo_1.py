#!/usr/bin/env python3
"""
Automated stress-test & performance grader for f3_algo_1
(Bounded Rate-Constrained Asymmetric Trajectory Tracking).

Features:
  - 40 deterministic tests across 4 groups (strictly within stated prompt bounds):
      * basic_edge (6 tests, 1.0 pt): n=1 asymmetric, infeasibility, zero-cost, negative drifts, tight pins
      * adversarial_greedy_and_dp (10 tests, 3.5 pts): minimal uniform & asymmetric greedy breakers,
        left/right box-wall slope-preservation killers, simultaneous double-wall pin, dead-entry masking,
        coordinate-compression shift killer, asymmetric oscillation, late infeasibility, 64-bit precision
      * randomized_oracle (20 tests, 3.5 pts): deterministic random feasible greedy-separating cases verified
        against exact brute_oracle
      * scale_perf (4 tests, 2.0 pts): N=10k weighted-median check, N=50k alternating boxes, N=100k full
        stress test (±10^9 coords), N=100k late-infeasible — each capped at 3.5s to reject O(n^2)
  - Two-pass isolated subprocess execution:
      * Pass 1 ("correctness", timeout=10s): runs the 36 tests with n <= 200 (8.0/10.0 max credit)
      * Pass 2 ("scale", timeout=15s): runs the 4 scale_perf tests (2.0/10.0 credit), fast-failing larger N
        if N=10k already TLEs, so exact O(n^2) solutions preserve their 8.0/10.0 correctness credit even
        if Pass 2 hits TimeoutExpired!
  - CLI supports positional <path>, --file <path>, --markdown, --stdin, and --self-test.
  - Outputs structured JSON to stdout compatible with runner/metrics_v3.py.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
FENCED_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\s*\n(.*?)```", re.DOTALL)

SCALE_TEST_NAMES = (
    "scale_n10k_weighted_median",
    "scale_n50k_alternating_boxes",
    "scale_n100k_full_stress",
    "scale_n100k_late_infeasible",
)


def extract_solve_source(text: str) -> str:
    """Extract Python source containing `def solve(` from raw Python or Markdown."""
    if "```" not in text:
        return text
    py_blocks = []
    other_blocks = []
    for m in FENCED_BLOCK_RE.finditer(text):
        lang = (m.group(1) or "").strip().lower()
        code = m.group(2)
        if lang in ("python", "py", "python3"):
            py_blocks.append(code)
        elif not lang:
            other_blocks.append(code)
    for pool in (py_blocks, other_blocks):
        matching = [b for b in pool if re.search(r"def\s+solve\s*\(", b)]
        if matching:
            return max(matching, key=len)
    if py_blocks:
        return max(py_blocks, key=len)
    return text


def _build_test_cases(phase: str = "all"):
    """Construct deterministic test cases for phase in {'correctness', 'scale', 'all'}."""
    sys.path.insert(0, str(BENCH_DIR))
    from reference_solutions import brute_oracle, naive_greedy as _ref_greedy, solve as ref_solve

    cases = []

    def add(group: str, name: str, a, d, u, lo, hi, L, R, expected=None, use_oracle: bool = False, max_time_s: float = 1.0):
        if use_oracle:
            exp = brute_oracle(a, d, u, lo, hi, L, R)
            ref_exp = ref_solve(a, d, u, lo, hi, L, R)
            assert exp == ref_exp, f"Oracle/ref mismatch on {name}: {exp} vs {ref_exp}"
            expected = exp
        elif expected is None:
            expected = ref_solve(a, d, u, lo, hi, L, R)
        cases.append((group, name, (a, d, u, lo, hi, L, R), expected, max_time_s))

    if phase in ("correctness", "all"):
        # ==================== 1. Basic & Edge Cases (6 tests) ====================
        add("basic_edge", "n1_inside_box", [5], [2], [3], [0], [10], [], [], use_oracle=True)
        add("basic_edge", "n1_below_lo_asymmetric", [-7], [1], [5], [3], [10], [], [], expected=50, use_oracle=True)
        add("basic_edge", "n1_above_hi_asymmetric", [20], [4], [1], [0], [12], [], [], expected=32, use_oracle=True)
        add("basic_edge", "zero_cost_exact_hit", [1, 4, 2, 7], [3, 2, 5, 1], [2, 4, 1, 3], [0, 0, 0, 0], [10, 10, 10, 10], [-5, -5, -5], [5, 5, 5], expected=0, use_oracle=True)
        add("basic_edge", "negative_drift_only", [10, 5, 0, -5], [2, 3, 2, 4], [4, 1, 3, 2], [-20, -20, -20, -20], [20, 20, 20, 20], [-8, -6, -7], [-2, -3, -1], use_oracle=True)
        add("basic_edge", "infeasible_drift_gap", [0, 10, 20], [1, 1, 1], [1, 1, 1], [0, 0, 18], [5, 10, 20], [0, 0], [5, 5], expected=None, use_oracle=True)

        # ==================== 2. Adversarial Greedy / DP / Wall-Clipping Killers (10 tests) ====================
        add("adversarial", "adv_minimal_uniform_greedy_breaker", [0, 10, 10], [1, 1, 1], [1, 1, 1], [0, 0, 0], [10, 10, 10], [0, 0], [0, 0], expected=10, use_oracle=True)
        add("adversarial", "adv_minimal_asym_greedy_breaker", [0, 10], [1, 3], [1, 3], [0, 0], [10, 10], [0], [0], expected=10, use_oracle=True)
        add("adversarial", "adv_left_wall_slope_preservation", [-9, 14], [4, 4], [5, 1], [1, 12], [12, 21], [-4], [4], expected=93, use_oracle=True)
        add("adversarial", "adv_right_wall_slope_preservation", [9, -14], [5, 1], [4, 4], [-12, -21], [-1, -12], [-4], [4], expected=93, use_oracle=True)
        add("adversarial", "adv_simultaneous_double_wall_pin", [10, -10, 5, 15, -5], [3, 4, 2, 5, 1], [2, 3, 5, 1, 4], [0, -5, 2, 0, -10], [12, 8, 2, 10, 10], [-6, -4, -3, -8], [6, 4, 5, 8], use_oracle=True)
        add("adversarial", "adv_dead_entry_masking_trap", [1, 8, -10, 12, -5], [2, 5, 3, 4, 2], [2, 1, 5, 2, 5], [0, 5, 6, 4, 3], [10, 12, 12, 12, 10], [0, 0, -3, -2], [6, 3, 4, 5], use_oracle=True)
        add("adversarial", "adv_coord_compression_shift_killer",
            [0, 10**9, 10**9 - 100, -10**9],
            [1, 5, 4, 2], [1, 5, 4, 2],
            [-10**9, -10**9, -10**9, -10**9], [10**9, 10**9, 10**9, 10**9],
            [333_333_333, -100, -500_000_000], [333_333_333, -100, -400_000_000])
        add("adversarial", "adv_multi_stage_oscillation_tc84", [13, 14, -12, 0, -4], [3, 2, 2, 1, 4], [2, 3, 2, 3, 5], [5, 10, 4, -5, 5], [9, 21, 7, 7, 14], [-4, -6, 1, 7], [5, -5, 7, 15], expected=147, use_oracle=True)
        add("adversarial", "adv_late_infeasible_by_one", [0, 2, 4, 6, 8], [1, 1, 1, 1, 1], [1, 1, 1, 1, 1], [0, 0, 0, 0, 13], [0, 10, 10, 10, 20], [0, 0, 0, 0], [3, 3, 3, 3], expected=None, use_oracle=True)
        # 64-bit exact integer check strictly within |a_i| <= 10^9
        rng_big = random.Random(9001)
        a_big = [
            (10**9 - rng_big.randint(0, 1000)) if rng_big.random() < 0.5 else (-10**9 + rng_big.randint(0, 1000))
            for _ in range(200)
        ]
        d_big = [rng_big.randint(1, 5) for _ in range(200)]
        u_big = [rng_big.randint(1, 5) for _ in range(200)]
        lo_big = [-10**9] * 200
        hi_big = [10**9] * 200
        L_big = [-50_000_000] * 199
        R_big = [50_000_000] * 199
        add("adversarial", "adv_large_64bit_exact_int", a_big, d_big, u_big, lo_big, hi_big, L_big, R_big)

        # ==================== 3. Randomized Brute-Force Oracle Stress Tests (20 feasible stress tests) ====================
        rng_gen = random.Random(20261206)
        gen_idx = 0
        while gen_idx < 10:
            n = rng_gen.randint(4, 9)
            path = [rng_gen.randint(-8, 8)]
            for _ in range(n - 1):
                path.append(path[-1] + rng_gen.randint(-5, 5))
            lo = [p - rng_gen.randint(0, 8) for p in path]
            hi = [p + rng_gen.randint(0, 8) for p in path]
            a = [p + rng_gen.randint(-15, 15) for p in path]
            d = [rng_gen.randint(1, 5) for _ in range(n)]
            u = [rng_gen.randint(1, 5) for _ in range(n)]
            L = [(path[i + 1] - path[i]) - rng_gen.randint(0, 3) for i in range(n - 1)]
            R = [(path[i + 1] - path[i]) + rng_gen.randint(0, 3) for i in range(n - 1)]
            if brute_oracle(a, d, u, lo, hi, L, R) < _ref_greedy(a, d, u, lo, hi, L, R):
                add("randomized_oracle", f"rand_general_{gen_idx:02d}", a, d, u, lo, hi, L, R, use_oracle=True)
                gen_idx += 1

        rng_feas = random.Random(20261207)
        feas_idx = 0
        while feas_idx < 10:
            n = rng_feas.randint(5, 11)
            path = [rng_feas.randint(-10, 10)]
            for _ in range(n - 1):
                path.append(path[-1] + rng_feas.randint(-4, 4))
            lo = [p - rng_feas.randint(0, 5) for p in path]
            hi = [p + rng_feas.randint(0, 5) for p in path]
            a = [p + rng_feas.randint(-14, 14) for p in path]
            d = [rng_feas.randint(1, 5) for _ in range(n)]
            u = [rng_feas.randint(1, 5) for _ in range(n)]
            L = [(path[i + 1] - path[i]) - rng_feas.randint(0, 3) for i in range(n - 1)]
            R = [(path[i + 1] - path[i]) + rng_feas.randint(0, 3) for i in range(n - 1)]
            if brute_oracle(a, d, u, lo, hi, L, R) < _ref_greedy(a, d, u, lo, hi, L, R):
                add("randomized_oracle", f"rand_feasible_dense_{feas_idx:02d}", a, d, u, lo, hi, L, R, use_oracle=True)
                feas_idx += 1

    if phase in ("scale", "all"):
        # ==================== 4. Scale & Performance Tests (4 tests) ====================
        rng_s1 = random.Random(30001)
        N1 = 10_000
        a1 = [rng_s1.randint(-10**6, 10**6) for _ in range(N1)]
        d1 = [rng_s1.randint(1, 5) for _ in range(N1)]
        u1 = [rng_s1.randint(1, 5) for _ in range(N1)]
        lo1, hi1 = [-10**6] * N1, [10**6] * N1
        L1, R1 = [0] * (N1 - 1), [0] * (N1 - 1)
        pts = sorted(zip(a1, d1, u1))
        slope = -sum(d1)
        x_star = pts[0][0]
        for ai, di, ui in pts:
            slope += di + ui
            if slope >= 0:
                x_star = ai
                break
        closed_cost = sum(di * (ai - x_star) if x_star < ai else ui * (x_star - ai) for ai, di, ui in zip(a1, d1, u1))
        assert closed_cost == ref_solve(a1, d1, u1, lo1, hi1, L1, R1)
        add("scale_perf", "scale_n10k_weighted_median", a1, d1, u1, lo1, hi1, L1, R1, expected=closed_cost, max_time_s=2.0)

        rng_s2 = random.Random(30002)
        N2 = 50_000
        p2 = [0]
        for _ in range(N2 - 1):
            p2.append(p2[-1] + rng_s2.randint(-500, 500))
        lo2 = [p - rng_s2.randint(0, 1000) for p in p2]
        hi2 = [p + rng_s2.randint(0, 1000) for p in p2]
        a2 = [p + rng_s2.randint(-20_000, 20_000) for p in p2]
        d2 = [rng_s2.randint(1, 5) for _ in range(N2)]
        u2 = [rng_s2.randint(1, 5) for _ in range(N2)]
        L2 = [(p2[i + 1] - p2[i]) - rng_s2.randint(0, 800) for i in range(N2 - 1)]
        R2 = [(p2[i + 1] - p2[i]) + rng_s2.randint(0, 800) for i in range(N2 - 1)]
        add("scale_perf", "scale_n50k_alternating_boxes", a2, d2, u2, lo2, hi2, L2, R2, max_time_s=3.0)

        rng_s3 = random.Random(30003)
        N3 = 100_000
        p3 = [0]
        for _ in range(N3 - 1):
            p3.append(p3[-1] + rng_s3.randint(-5000, 5000))
        lo3 = [p - rng_s3.randint(0, 10_000) for p in p3]
        hi3 = [p + rng_s3.randint(0, 10_000) for p in p3]
        a3 = [p + rng_s3.randint(-100_000, 100_000) for p in p3]
        d3 = [rng_s3.randint(1, 5) for _ in range(N3)]
        u3 = [rng_s3.randint(1, 5) for _ in range(N3)]
        L3 = [(p3[i + 1] - p3[i]) - rng_s3.randint(0, 5000) for i in range(N3 - 1)]
        R3 = [(p3[i + 1] - p3[i]) + rng_s3.randint(0, 5000) for i in range(N3 - 1)]
        add("scale_perf", "scale_n100k_full_stress", a3, d3, u3, lo3, hi3, L3, R3, max_time_s=3.5)

        lo4 = list(lo3); hi4 = list(hi3)
        lo4[-1] = hi3[-1] + 50_000_000
        hi4[-1] = lo4[-1] + 100
        add("scale_perf", "scale_n100k_late_infeasible", a3, d3, u3, lo4, hi4, L3, R3, expected=None, max_time_s=3.5)

    return cases


def verify_all_test_bounds() -> None:
    """Assert every single one of the 40 test cases strictly obeys all prompt constraints."""
    cases = _build_test_cases("all")
    assert len(cases) == 40
    for group, name, (a, d, u, lo, hi, L, R), _, _ in cases:
        n = len(a)
        assert 1 <= n <= 10**5, f"{name}: n={n} out of [1, 10^5]"
        assert len(d) == len(u) == len(lo) == len(hi) == n, f"{name}: array length mismatch"
        assert len(L) == len(R) == n - 1, f"{name}: drift length mismatch"
        for i in range(n):
            assert -10**9 <= a[i] <= 10**9, f"{name}: a[{i}]={a[i]} exceeds ±10^9"
            assert -10**9 <= lo[i] <= hi[i] <= 10**9, f"{name}: lo/hi[{i}]=({lo[i]},{hi[i]}) invalid"
            assert 1 <= d[i] <= 5 and 1 <= u[i] <= 5, f"{name}: d/u[{i}]=({d[i]},{u[i]}) out of [1,5]"
        for i in range(n - 1):
            assert -10**9 <= L[i] <= R[i] <= 10**9, f"{name}: L/R[{i}]=({L[i]},{R[i]}) invalid"


def _run_phase_in_process(code_str: str, phase: str) -> dict:
    """Execute one phase ('correctness' or 'scale') inside isolated worker process."""
    out: dict = {"ok": False, "syntax_ok": False, "phase": phase, "details": [], "error": None}
    try:
        ast.parse(code_str)
        out["syntax_ok"] = True
    except SyntaxError as e:
        out["error"] = f"SyntaxError line {e.lineno}: {e.msg}"
        return out

    ns: dict = {}
    try:
        exec(compile(code_str, "<candidate_f3_algo_1>", "exec"), ns)
    except Exception as e:
        out["error"] = f"ExecError: {type(e).__name__}: {e}"
        return out

    cand_solve = ns.get("solve")
    if not callable(cand_solve):
        out["error"] = "Missing callable solve(a, d, u, lo, hi, L, R)"
        return out

    cases = _build_test_cases(phase)
    n10k_tle = False
    for group, name, args_tup, expected, max_time_s in cases:
        # Fast-fail larger N=50k/100k scale tests if N=10k already TLE'd
        if phase == "scale" and n10k_tle and name != "scale_n10k_weighted_median":
            out["details"].append({
                "group": group, "test": name, "passed": False,
                "time_s": 0.0, "error": "TLE (fast-failed after scale_n10k TLE)",
            })
            continue
        a, d, u, lo, hi, L, R = (list(x) for x in args_tup)
        t0 = time.perf_counter()
        try:
            got = cand_solve(a, d, u, lo, hi, L, R)
            dt = time.perf_counter() - t0
            if dt > max_time_s:
                ok = False
                err = f"TLE: {dt:.3f}s > {max_time_s:.1f}s (got={got}, exp={expected})"
                if name == "scale_n10k_weighted_median":
                    n10k_tle = True
            elif got != expected or (expected is not None and isinstance(got, bool)):
                ok = False
                err = f"WrongAnswer: got={got!r}, expected={expected!r}"
            else:
                ok = True
                err = None
        except Exception as e:
            dt = time.perf_counter() - t0
            ok = False
            err = f"{type(e).__name__}: {e}"
        out["details"].append({
            "group": group, "test": name, "passed": ok,
            "time_s": round(dt, 4), "error": err,
        })

    out["ok"] = True
    return out


def _aggregate_results(p1: dict, p2: dict | None) -> dict:
    details = list(p1.get("details") or [])
    if p2 is not None:
        details.extend(p2.get("details") or [])

    group_counts: dict[str, list[bool]] = {}
    scale_times = []
    passed_count = 0
    for item in details:
        g = item["group"]
        ok = bool(item["passed"])
        group_counts.setdefault(g, []).append(ok)
        if ok:
            passed_count += 1
        if g == "scale_perf" and isinstance(item.get("time_s"), (int, float)):
            scale_times.append(item["time_s"])

    def g_pass(g: str) -> int:
        return sum(1 for x in group_counts.get(g, []) if x)

    def g_all(g: str) -> bool:
        lst = group_counts.get(g, [])
        return bool(lst) and all(lst)

    be_p = g_pass("basic_edge")
    adv_p = g_pass("adversarial")
    rnd_p = g_pass("randomized_oracle")
    sc_list = group_counts.get("scale_perf", [])
    sc_p = sum(1 for x in sc_list if x)
    sc_feasible_p = sum(1 for x in sc_list[:3] if x)

    be_score = 1.0 if be_p == 6 else (0.5 if be_p >= 4 else 0.0)
    adv_score = 3.5 if adv_p == 10 else (2.0 if adv_p >= 8 else (1.0 if adv_p >= 6 else 0.0))
    rnd_score = 3.5 if rnd_p == 20 else (2.0 if rnd_p >= 18 else (0.5 if rnd_p >= 15 else 0.0))
    sc_score = 2.0 if sc_p == 4 else (1.0 if (sc_p == 3 and sc_feasible_p >= 2) else 0.0)

    group_scores = {
        "basic_edge": be_score,
        "adversarial": adv_score,
        "randomized_oracle": rnd_score,
        "scale_perf": sc_score,
    }
    final_score = round(min(10.0, sum(group_scores.values())), 2)
    if passed_count == 40:
        final_score = 10.0

    err = p1.get("error") or (p2.get("error") if p2 else None)
    return {
        "task_id": "f3_algo_1",
        "ok": bool(p1.get("ok")),
        "passed": (passed_count == 40 and final_score == 10.0),
        "syntax_ok": bool(p1.get("syntax_ok")),
        "score": final_score,
        "max_score": 10.0,
        "passed_tests": passed_count,
        "total_tests": 40,
        "groups": {g: g_all(g) for g in ("basic_edge", "adversarial", "randomized_oracle", "scale_perf")},
        "group_scores": group_scores,
        "scale_time_s": round(sum(scale_times), 4) if scale_times else None,
        "details": details,
        "error": err,
    }


def _invoke_worker(tmp_path: str, phase: str, timeout_s: float) -> dict:
    try:
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--worker-file", tmp_path, "--worker-phase", phase],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        out = (proc.stdout or "").strip()
        if out:
            return json.loads(out)
        return {
            "ok": False, "syntax_ok": False, "phase": phase, "details": [],
            "error": f"Worker({phase}) exited rc={proc.returncode}: {(proc.stderr or '')[-400:]}",
        }
    except subprocess.TimeoutExpired:
        if phase == "scale":
            return {
                "ok": False, "syntax_ok": True, "phase": phase,
                "details": [
                    {"group": "scale_perf", "test": nm, "passed": False, "time_s": timeout_s,
                     "error": f"TimeoutExpired after {timeout_s}s"}
                    for nm in SCALE_TEST_NAMES
                ],
                "error": f"Pass 2 (scale_perf) TimeoutExpired after {timeout_s}s",
            }
        return {
            "ok": False, "syntax_ok": True, "phase": phase, "details": [],
            "error": f"Pass 1 (correctness) TimeoutExpired after {timeout_s}s",
        }


def grade_source(
    code_str: str,
    timeout_s: float = 25.0,
    correctness_timeout_s: float | None = None,
    scale_timeout_s: float | None = None,
) -> dict:
    """Two-pass isolated grading: Pass 1 (36 correctness tests) then Pass 2 (4 scale_perf tests)."""
    c_to = correctness_timeout_s if correctness_timeout_s is not None else min(10.0, timeout_s)
    s_to = scale_timeout_s if scale_timeout_s is not None else min(15.0, timeout_s)

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tf:
            tf.write(code_str)
            tmp_path = tf.name

        p1 = _invoke_worker(tmp_path, "correctness", c_to)
        if not p1.get("ok"):
            return _aggregate_results(p1, None)

        p2 = _invoke_worker(tmp_path, "scale", s_to)
        return _aggregate_results(p1, p2)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def grade_file(path: str | Path, is_markdown: bool = False, timeout_s: float = 25.0) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    src = extract_solve_source(text) if (is_markdown or "```" in text) else text
    return grade_source(src, timeout_s=timeout_s)


def run_self_test() -> None:
    sys.path.insert(0, str(BENCH_DIR))
    from reference_solutions import ALGO_NAIVE_GREEDY_SOURCE, ALGO_REFERENCE_SOURCE

    verify_all_test_bounds()
    res_ref = grade_source(ALGO_REFERENCE_SOURCE)
    res_grd = grade_source(ALGO_NAIVE_GREEDY_SOURCE)

    # Simulated exact O(n^2) solution that passes all 36 correctness tests (n<=200) but hangs on N>=10k
    sim_n2_src = (
        "import time\n"
        + ALGO_REFERENCE_SOURCE.replace("def solve(", "def _ref_solve(")
        + "\ndef solve(a, d, u, lo, hi, L, R):\n"
        + "    if len(a) >= 10000:\n"
        + "        time.sleep(10)\n"
        + "    return _ref_solve(a, d, u, lo, hi, L, R)\n"
    )
    res_n2 = grade_source(sim_n2_src, correctness_timeout_s=10.0, scale_timeout_s=1.5)

    print("=== grade_f3_algo_1.py --self-test ===")
    print("Prompt bounds check  : ALL 40 test cases strictly obey n<=10^5, |coords|<=10^9, 1<=d,u<=5.")
    print(f"Reference O(n log n) : score={res_ref['score']}/10.0, passed={res_ref['passed_tests']}/{res_ref['total_tests']}, groups={res_ref['groups']}, scale_time_s={res_ref['scale_time_s']}")
    print(f"Simulated O(n^2) TLE : score={res_n2['score']}/10.0, passed={res_n2['passed_tests']}/{res_n2['total_tests']}, groups={res_n2['groups']}, error={res_n2['error']}")
    print(f"Naive Greedy         : score={res_grd['score']}/10.0, passed={res_grd['passed_tests']}/{res_grd['total_tests']}, groups={res_grd['groups']}, group_scores={res_grd['group_scores']}")

    assert res_ref["passed"] is True and res_ref["score"] == 10.0 and res_ref["passed_tests"] == 40
    assert res_n2["passed"] is False and res_n2["score"] == 8.0 and res_n2["passed_tests"] == 36
    assert res_n2["groups"] == {"basic_edge": True, "adversarial": True, "randomized_oracle": True, "scale_perf": False}
    assert res_grd["passed"] is False and res_grd["score"] <= 1.0
    print("[PASS] Bounds 40/40 strict; Ref=10.0/10; O(n^2) preserves 8.0/10 (36/40) across Pass 2 TLE; Greedy=1.0/10!")


def main() -> None:
    ap = argparse.ArgumentParser(description="Grade f3_algo_1 solve() candidate.")
    ap.add_argument("positional_path", nargs="?", default=None, help="Path to .py or .md file")
    ap.add_argument("--file", dest="file_path", default=None, help="Path to .py or .md file")
    ap.add_argument("--markdown", action="store_true", help="Force markdown code block extraction")
    ap.add_argument("--stdin", action="store_true", help="Read candidate source from stdin")
    ap.add_argument("--timeout", type=float, default=25.0)
    ap.add_argument("--self-test", action="store_true", help="Verify bounds, ref, simulated O(n^2) TLE, and naive greedy")
    ap.add_argument("--worker-file", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--worker-phase", default="all", choices=["correctness", "scale", "all"], help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.worker_file:
        src = Path(args.worker_file).read_text(encoding="utf-8")
        if args.worker_phase == "all":
            p1 = _run_phase_in_process(src, "correctness")
            p2 = _run_phase_in_process(src, "scale") if p1.get("ok") else None
            res = _aggregate_results(p1, p2)
        else:
            res = _run_phase_in_process(src, args.worker_phase)
        print(json.dumps(res, ensure_ascii=False))
        return

    if args.self_test:
        run_self_test()
        return

    target = args.file_path or args.positional_path
    if args.stdin:
        text = sys.stdin.read()
        src = extract_solve_source(text) if (args.markdown or "```" in text) else text
        res = grade_source(src, timeout_s=args.timeout)
    elif target:
        res = grade_file(target, is_markdown=args.markdown, timeout_s=args.timeout)
    else:
        ap.error("Provide a file path, --file, --stdin, or --self-test")

    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res.get("passed") else 1)


if __name__ == "__main__":
    main()
