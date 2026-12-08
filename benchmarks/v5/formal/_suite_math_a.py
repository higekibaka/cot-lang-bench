"""Deterministic grading specs and strict evaluator for CoT-Lang-Bench v5 Formal Math Shard A.

Tasks:
  - v5_math_04: Linear, labeled cyclic, Dyck, and balanced cyclic lattice paths avoiding {UUDD, DDUU}
  - v5_math_05: Affine point counts of Fermat & twisted diagonal quartic curves over F_109, F_{109^2}, F_{109^3}
  - v5_math_06: Non-symmetric pentadiagonal Toeplitz determinant, corner inverse, and inverse-trace asymptotics
  - v5_math_07: Zero-mean skewed (+2/-1) random walk overshoot probability, conditional stopping time & variance

Interface contract:
  - MATH_SPECS: dict[str, dict[str, dict[str, Any]]]
  - grade_math(task_id: str, parsed_json: dict[str, Any]) -> dict[str, Any]

Security invariant:
  NEVER imports `ref_solutions_math_a.py`.

Strict grading invariants:
  - bool is NEVER treated as int.
  - Exact integer fields require JSON int (rejects bool, float, str).
  - Exact reduced fraction fields require canonical reduced string "p/q" with
    q > 0, gcd(|p|, q) == 1, no leading zeros, no spaces around '/', no float hacks.
  - `passed` requires `score >= 9.99` (i.e. ALL fields exact).
"""

from __future__ import annotations

from fractions import Fraction
import math
import re
from typing import Any


MATH_SPECS: dict[str, dict[str, dict[str, Any]]] = {
    "v5_math_04": {
        "q1_linear_n16": {
            "kind": "int",
            "expected": 11684,
            "weight": 1.5,
            "pass_tier": 1,
        },
        "q2_cyclic_n16": {
            "kind": "int",
            "expected": 8180,
            "weight": 2.0,
            "pass_tier": 1,
        },
        "q3_nonneg_path_m10": {
            "kind": "int",
            "expected": 1780,
            "weight": 2.5,
            "pass_tier": 2,
        },
        "q4_balanced_cyclic_m8": {
            "kind": "int",
            "expected": 890,
            "weight": 4.0,
            "pass_tier": 2,
        },
    },
    "v5_math_05": {
        "q1_fermat_fp": {
            "kind": "int",
            "expected": 104,
            "weight": 1.5,
            "pass_tier": 1,
        },
        "q2_fermat_fp2": {
            "kind": "int",
            "expected": 12424,
            "weight": 2.0,
            "pass_tier": 1,
        },
        "q3_twisted_fp": {
            "kind": "int",
            "expected": 64,
            "weight": 2.5,
            "pass_tier": 2,
        },
        "q4_twisted_fp3": {
            "kind": "int",
            "expected": 1293856,
            "weight": 4.0,
            "pass_tier": 2,
        },
    },
    "v5_math_06": {
        "q1_det_limit": {
            "kind": "reduced_frac",
            "expected": Fraction(25, 6),
            "weight": 1.5,
            "pass_tier": 1,
        },
        "q2_corner_inv_limit": {
            "kind": "reduced_frac",
            "expected": Fraction(3, 50),
            "weight": 2.0,
            "pass_tier": 1,
        },
        "q3_trace_inv_limit": {
            "kind": "reduced_frac",
            "expected": Fraction(1, 18),
            "weight": 2.5,
            "pass_tier": 2,
        },
        "q4_trace_inv2_limit": {
            "kind": "reduced_frac",
            "expected": Fraction(1, 810),
            "weight": 4.0,
            "pass_tier": 2,
        },
    },
    "v5_math_07": {
        "q1_prob_reach_upper": {
            "kind": "reduced_frac",
            "expected": Fraction(857, 1593),
            "weight": 1.5,
            "pass_tier": 1,
        },
        "q2_expected_stop_time": {
            "kind": "reduced_frac",
            "expected": Fraction(1910, 177),
            "weight": 2.0,
            "pass_tier": 1,
        },
        "q3_cond_expected_time_overshoot": {
            "kind": "reduced_frac",
            "expected": Fraction(4490, 413),
            "weight": 2.5,
            "pass_tier": 2,
        },
        "q4_variance_stop_time": {
            "kind": "reduced_frac",
            "expected": Fraction(38620, 531),
            "weight": 4.0,
            "pass_tier": 2,
        },
    },
}

# Canonical reduced fraction string: "p/q" with no leading '+' or zeros, q >= 1, no inner spaces.
_CANONICAL_FRAC_RE = re.compile(r"^(0|-?[1-9]\d*)/([1-9]\d*)$")


def _check_strict_int(raw: Any, expected: int) -> tuple[bool, str]:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return (False, f"type error: expected int, got {type(raw).__name__} ({raw!r})")
    if raw == expected:
        return (True, f"{raw}")
    return (False, f"got={raw}, expected={expected}")


def _check_strict_reduced_frac(raw: Any, expected: Fraction) -> tuple[bool, str]:
    exp_str = f"{expected.numerator}/{expected.denominator}"
    if not isinstance(raw, str):
        return (False, f"type error: expected reduced fraction str 'p/q', got {type(raw).__name__} ({raw!r})")
    s = raw.strip()
    m = _CANONICAL_FRAC_RE.fullmatch(s)
    if not m:
        return (False, f"format error: {raw!r} is not canonical reduced 'p/q' (expected {exp_str!r})")
    num = int(m.group(1))
    den = int(m.group(2))
    if den <= 0:
        return (False, f"invalid denominator in {raw!r}")
    if math.gcd(abs(num), den) != 1:
        return (False, f"unreduced fraction {raw!r}: gcd({abs(num)}, {den}) != 1 (expected {exp_str!r})")
    got_frac = Fraction(num, den)
    if got_frac == expected:
        return (True, exp_str)
    return (False, f"got={s!r}, expected={exp_str!r}")


def _check_strict_int_list(raw: Any, expected: list[int]) -> tuple[bool, str]:
    if not isinstance(raw, list):
        return (False, f"type error: expected list[int], got {type(raw).__name__}")
    if any(isinstance(x, bool) or not isinstance(x, int) for x in raw):
        return (False, f"element type error in list: {raw!r}")
    if raw == expected:
        return (True, repr(raw))
    return (False, f"got={raw!r}, expected={expected!r}")


def grade_math(task_id: str, parsed_json: dict[str, Any]) -> dict[str, Any]:
    """Deterministically grade a parsed JSON object for Formal Math Shard A (`v5_math_04..07`)."""
    if task_id not in MATH_SPECS:
        raise KeyError(f"Unknown formal math shard-A task_id: {task_id!r}")

    spec = MATH_SPECS[task_id]
    total_cases = len(spec)

    if not isinstance(parsed_json, dict):
        return {
            "task_id": task_id,
            "score": 0.0,
            "passed": False,
            "passed_cases": 0,
            "total_cases": total_cases,
            "pass1_score": 0.0,
            "pass2_score": 0.0,
            "error": f"Expected JSON object (dict), got {type(parsed_json).__name__}",
            "details": [f"FAIL: parsed payload is {type(parsed_json).__name__}, not dict"],
        }

    details: list[str] = []
    passed_cases = 0
    pass1_score = 0.0
    pass2_score = 0.0

    for field, cfg in spec.items():
        if field not in parsed_json:
            details.append(f"FAIL {field}: missing key")
            continue

        raw = parsed_json[field]
        kind = cfg["kind"]
        expected = cfg["expected"]
        weight = float(cfg["weight"])
        tier = int(cfg.get("pass_tier", 1))

        if kind == "int":
            ok, msg = _check_strict_int(raw, expected)
        elif kind == "reduced_frac":
            ok, msg = _check_strict_reduced_frac(raw, expected)
        elif kind == "int_list":
            ok, msg = _check_strict_int_list(raw, expected)
        else:
            raise ValueError(f"Unsupported field kind {kind!r} in {task_id}.{field}")

        if ok:
            passed_cases += 1
            if tier == 1:
                pass1_score += weight
            else:
                pass2_score += weight
            details.append(f"PASS {field} (+{weight:.1f}): {msg}")
        else:
            details.append(f"FAIL {field} (0/{weight:.1f}): {msg}")

    pass1_score = round(pass1_score, 4)
    pass2_score = round(pass2_score, 4)
    score = round(min(10.0, pass1_score + pass2_score), 4)
    passed = (score >= 9.99) and (passed_cases == total_cases)

    return {
        "task_id": task_id,
        "score": score,
        "passed": passed,
        "passed_cases": passed_cases,
        "total_cases": total_cases,
        "pass1_score": pass1_score,
        "pass2_score": pass2_score,
        "error": None,
        "details": details,
    }
