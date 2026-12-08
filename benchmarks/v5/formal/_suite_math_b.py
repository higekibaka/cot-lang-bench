"""Deterministic grading specs and strict evaluator for CoT-Lang-Bench v5 Formal Math Shard B.

Tasks:
  - v5_math_08: Even-intersection 4-uniform set systems exact extremal bound & extremal family counts
  - v5_math_09: Quadratic-irrational sqrt(7) weighted floor sums at Pell & multi-orbit Diophantine solutions
  - v5_math_10: Jumping token-strip impartial game exact nimber & P-position counts on 2^m and 3*2^m boards
  - v5_math_11: Primitive-angle rational trigonometric sums with cyclotomic-Fibonacci cancellation

Exports:
  - MATH_SPECS: dict[str, dict[str, dict[str, Any]]]
  - grade_math(task_id: str, parsed_json: dict[str, Any]) -> dict[str, Any]

Security invariant:
  NEVER imports `ref_solutions_math_b.py`.

Strict grading invariants:
  - bool is NEVER treated as int.
  - Exact integer fields require JSON int (rejects bool, float, str).
  - Exact reduced fraction fields require canonical reduced string "p/q" with
    q >= 1, gcd(|p|, q) == 1, no leading zeros, no spaces around '/', optional '-' only on numerator.
  - `passed` requires `score >= 9.99` (i.e. ALL fields exact).
"""

from __future__ import annotations

from fractions import Fraction
import math
import re
from typing import Any


MATH_SPECS: dict[str, dict[str, dict[str, Any]]] = {
    "v5_math_08": {
        "q1_max_n8": {
            "kind": "int",
            "expected": 14,
            "weight": 1.5,
            "pass_tier": 1,
        },
        "q2_count_n8": {
            "kind": "int",
            "expected": 30,
            "weight": 2.0,
            "pass_tier": 1,
        },
        "q3_count_n12": {
            "kind": "int",
            "expected": 25245,
            "weight": 2.5,
            "pass_tier": 2,
        },
        "q4_count_n15": {
            "kind": "int",
            "expected": 7818525,
            "weight": 4.0,
            "pass_tier": 2,
        },
    },
    "v5_math_09": {
        "q1_S1_y3": {
            "kind": "int",
            "expected": 774809,
            "weight": 1.5,
            "pass_tier": 1,
        },
        "q2_S2_y3": {
            "kind": "int",
            "expected": 395459865,
            "weight": 2.0,
            "pass_tier": 1,
        },
        "q3_S3_y3": {
            "kind": "int",
            "expected": 1045901363,
            "weight": 2.5,
            "pass_tier": 2,
        },
        "q4_S2_v6": {
            "kind": "int",
            "expected": 106580755,
            "weight": 4.0,
            "pass_tier": 2,
        },
    },
    "v5_math_10": {
        "q1_pile_m_5tokens": {
            "kind": "int",
            "expected": 21,
            "weight": 1.5,
            "pass_tier": 1,
        },
        "q2_P_pos_N32_k4": {
            "kind": "int",
            "expected": 1240,
            "weight": 2.0,
            "pass_tier": 1,
        },
        "q3_P_pos_N32_k6": {
            "kind": "int",
            "expected": 28336,
            "weight": 2.5,
            "pass_tier": 2,
        },
        "q4_P_pos_N48_k4": {
            "kind": "int",
            "expected": 3300,
            "weight": 4.0,
            "pass_tier": 2,
        },
    },
    "v5_math_11": {
        "q1_S1_n30_m0": {
            "kind": "reduced_frac",
            "expected": Fraction(214, 61),
            "weight": 1.5,
            "pass_tier": 1,
        },
        "q2_S1_n30_m7": {
            "kind": "reduced_frac",
            "expected": Fraction(-18, 61),
            "weight": 2.0,
            "pass_tier": 1,
        },
        "q3_S2_n30_m7": {
            "kind": "reduced_frac",
            "expected": Fraction(26, 3721),
            "weight": 2.5,
            "pass_tier": 2,
        },
        "q4_S2_n42_m5": {
            "kind": "reduced_frac",
            "expected": Fraction(101841, 177241),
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
    """Deterministically grade a parsed JSON object for a Formal Math Shard B task."""
    if task_id not in MATH_SPECS:
        raise KeyError(f"Unknown formal math_b task_id: {task_id!r}")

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
