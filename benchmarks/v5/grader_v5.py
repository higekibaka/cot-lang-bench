"""CoT-Lang-Bench v5 deterministic grader and isolated sandbox verifier.

Public interface for `runner/run_v5.py`:
    grade_response(task_id: str, response_text: str, timeout_s: float = 15.0) -> dict

Canonical return schema:
    {
        "task_id": str,
        "score": float,          # 0.0 ~ 10.0
        "passed": bool,          # score >= 9.99
        "passed_cases": int,
        "total_cases": int,
        "pass1_score": float,
        "pass2_score": float,
        "error": str | None,
        "details": list[str],
    }

Supports both:
  - Pilot suites: `benchmarks/_suite_{math,code,audit}_v5.py`
  - Formal shard suites: `benchmarks/formal/_suite_{math,code,audit}_{a,b}.py`

Security invariant:
    `ref_solutions_*` modules (Pilot or Formal) are NEVER imported by
    `grade_response()` and NEVER exposed to any candidate subprocess. They are
    imported ONLY inside `--self-test`.
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import sys
import time
from typing import Any

# Ensure sibling helper modules inside benchmarks/ are importable regardless of cwd
_BENCH_DIR = os.path.dirname(os.path.abspath(__file__))
_FORMAL_DIR = os.path.join(_BENCH_DIR, "formal")
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from _sandbox import (  # noqa: E402
    extract_json_object,
    extract_python_code,
    run_multifile_sandbox_pass,
    run_sandbox_pass,
    validate_rel_posix_path,
)

TASKS_PATH = os.path.join(_BENCH_DIR, "tasks_v5_pilot.json")
FORMAL_TASKS_PATH = os.path.join(_BENCH_DIR, "tasks_v5_formal.json")

_PILOT_SUITE_ENTRIES: tuple[tuple[str, str, str, str], ...] = (
    # (label, track, suite_module, ref_module)
    ("pilot:math", "math", "_suite_math_v5", "ref_solutions_math_v5"),
    ("pilot:code", "code", "_suite_code_v5", "ref_solutions_code_v5"),
    ("pilot:audit", "audit", "_suite_audit_v5", "ref_solutions_audit_v5"),
)

_FORMAL_SUITE_ENTRIES: tuple[tuple[str, str, str, str], ...] = (
    # (label, track, suite_module, ref_module)
    ("formal:math_a", "math", "_suite_math_a", "ref_solutions_math_a"),
    ("formal:math_b", "math", "_suite_math_b", "ref_solutions_math_b"),
    ("formal:code_a", "code", "_suite_code_a", "ref_solutions_code_a"),
    ("formal:code_b", "code", "_suite_code_b", "ref_solutions_code_b"),
    ("formal:audit_a", "audit", "_suite_audit_a", "ref_solutions_audit_a"),
    ("formal:audit_b", "audit", "_suite_audit_b", "ref_solutions_audit_b"),
)

_REF_MODULES = tuple(e[3] for e in (_PILOT_SUITE_ENTRIES + _FORMAL_SUITE_ENTRIES))

_SUITE_CACHE: dict[str, Any] = {}


def _ensure_formal_dir_on_path() -> None:
    if os.path.isdir(_FORMAL_DIR) and _FORMAL_DIR not in sys.path:
        sys.path.append(_FORMAL_DIR)


def _has_any_formal_shard() -> bool:
    if not os.path.isdir(_FORMAL_DIR):
        return False
    return any(
        os.path.isfile(os.path.join(_FORMAL_DIR, f"{suite_mod}.py"))
        for _, _, suite_mod, _ in _FORMAL_SUITE_ENTRIES
    )


def _lazy_import_suite(mod_name: str, is_formal: bool = False) -> Any | None:
    """Lazily import a pilot or formal shard suite module; return None cleanly if absent."""
    if mod_name in _SUITE_CACHE:
        return _SUITE_CACHE[mod_name]
    if is_formal:
        shard_path = os.path.join(_FORMAL_DIR, f"{mod_name}.py")
        if not os.path.isfile(shard_path):
            return None
        _ensure_formal_dir_on_path()
    else:
        pilot_path = os.path.join(_BENCH_DIR, f"{mod_name}.py")
        if not os.path.isfile(pilot_path):
            return None
    try:
        mod = importlib.import_module(mod_name)
    except ModuleNotFoundError as exc:
        if exc.name == mod_name:
            return None
        raise
    _SUITE_CACHE[mod_name] = mod
    return mod


def _get_code_suites(mod: Any) -> dict[str, Any]:
    suites = getattr(mod, "CODE_SUITES_V5", None)
    if suites is None:
        suites = getattr(mod, "CODE_SUITES", {})
    return suites if isinstance(suites, dict) else {}


def _get_math_specs_and_fn(mod: Any) -> tuple[dict[str, Any], Any]:
    specs = getattr(mod, "MATH_SPECS_V5", None)
    if specs is None:
        specs = getattr(mod, "MATH_SPECS", {})
    fn = getattr(mod, "grade_math_v5", None)
    if fn is None:
        fn = getattr(mod, "grade_math", None)
    return (specs if isinstance(specs, dict) else {}), fn


def _get_audit_specs_and_fn(mod: Any) -> tuple[dict[str, Any], Any]:
    specs = getattr(mod, "AUDIT_SPECS_V5", None)
    if specs is None:
        specs = getattr(mod, "AUDIT_SPECS", {})
    fn = getattr(mod, "grade_audit_v5", None)
    if fn is None:
        fn = getattr(mod, "grade_audit", None)
    return (specs if isinstance(specs, dict) else {}), fn


def load_tasks(path: str = TASKS_PATH) -> list[dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _values_equal(got: Any, expected: Any) -> bool:
    """Strict structural JSON comparison (bool != int; float tolerance 1e-9)."""
    if expected is None:
        return got is None
    if isinstance(expected, bool):
        return isinstance(got, bool) and got is expected
    if isinstance(expected, int):
        return not isinstance(got, bool) and isinstance(got, int) and got == expected
    if isinstance(expected, float):
        if isinstance(got, bool) or not isinstance(got, (int, float)):
            return False
        return math.isfinite(float(got)) and abs(float(got) - expected) <= 1e-9
    if isinstance(expected, str):
        return isinstance(got, str) and got == expected
    if isinstance(expected, (list, tuple)):
        if not isinstance(got, (list, tuple)) or len(got) != len(expected):
            return False
        return all(_values_equal(g, e) for g, e in zip(got, expected))
    if isinstance(expected, dict):
        if not isinstance(got, dict) or set(got.keys()) != set(expected.keys()):
            return False
        return all(_values_equal(got[k], expected[k]) for k in expected)
    return got == expected


def _normalize_result(task_id: str, raw: dict[str, Any]) -> dict[str, Any]:
    score = round(max(0.0, min(10.0, float(raw.get("score", 0.0)))), 4)
    p1 = round(max(0.0, float(raw.get("pass1_score", 0.0))), 4)
    p2 = round(max(0.0, float(raw.get("pass2_score", 0.0))), 4)
    passed = bool(raw.get("passed", score >= 9.99)) and (score >= 9.99)
    err = raw.get("error")
    details = raw.get("details")
    return {
        "task_id": task_id,
        "score": score,
        "passed": passed,
        "passed_cases": int(raw.get("passed_cases", 0)),
        "total_cases": int(raw.get("total_cases", 0)),
        "pass1_score": p1,
        "pass2_score": p2,
        "error": None if err is None else str(err),
        "details": [str(d) for d in details] if isinstance(details, list) else [],
    }


def _zero_result(task_id: str, total_cases: int, error: str, detail: str | None = None) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "score": 0.0,
        "passed": False,
        "passed_cases": 0,
        "total_cases": int(total_cases),
        "pass1_score": 0.0,
        "pass2_score": 0.0,
        "error": error,
        "details": [detail or f"FAIL: {error}"],
    }


def _evaluate_dual_pass_results(
    task_id: str,
    p1_cases: list[dict[str, Any]],
    p2_cases: list[dict[str, Any]],
    expected: dict[str, Any],
    res1: dict[str, Any],
    run_pass2_fn: Any,
) -> dict[str, Any]:
    total_p1 = len(p1_cases)
    total_p2 = len(p2_cases)
    total_cases = total_p1 + total_p2

    details: list[str] = []
    errors: list[str] = []

    # --- Pass 1 (Correctness: 8.0 points) ---
    p1_passed = 0
    if res1["timed_out"]:
        errors.append(f"Pass 1 {res1['load_error']}")
        details.append(f"FAIL Pass 1: {res1['load_error']}")
    elif res1["load_error"]:
        errors.append(f"Pass 1 load error: {res1['load_error']}")
        details.append(f"FAIL Pass 1 load: {res1['load_error']}")
    else:
        by_id1 = {item["id"]: item for item in res1["results"]}
        for c in p1_cases:
            cid = c["id"]
            item = by_id1.get(cid)
            if item is None:
                details.append(f"FAIL {cid}: missing result")
            elif not item["ok"]:
                details.append(f"FAIL {cid}: {item['err']}")
            elif _values_equal(item["val"], expected[cid]):
                p1_passed += 1
                details.append(f"PASS {cid} ({item['elapsed_s']:.3f}s)")
            else:
                details.append(
                    f"FAIL {cid}: mismatch (got={repr(item['val'])[:160]}, exp={repr(expected[cid])[:160]})"
                )

    pass1_score = round(8.0 * p1_passed / total_p1, 4) if total_p1 > 0 else 0.0

    # --- Pass 2 (Scale / Adversarial: 2.0 points, isolated subprocess) ---
    p2_passed = 0
    if total_p2 == 0:
        pass2_score = 2.0 if p1_passed == total_p1 and total_p1 > 0 else 0.0
    elif res1["timed_out"] or (res1["load_error"] and p1_passed == 0):
        details.append("SKIP Pass 2: Pass 1 failed to load or timed out")
        pass2_score = 0.0
    else:
        res2 = run_pass2_fn()
        if res2["timed_out"]:
            errors.append(f"Pass 2 {res2['load_error']}")
            details.append(f"FAIL Pass 2: {res2['load_error']}")
        elif res2["load_error"]:
            errors.append(f"Pass 2 load error: {res2['load_error']}")
            details.append(f"FAIL Pass 2 load: {res2['load_error']}")
        else:
            by_id2 = {item["id"]: item for item in res2["results"]}
            for c in p2_cases:
                cid = c["id"]
                item = by_id2.get(cid)
                if item is None:
                    details.append(f"FAIL {cid}: missing result")
                elif not item["ok"]:
                    details.append(f"FAIL {cid}: {item['err']}")
                elif _values_equal(item["val"], expected[cid]):
                    p2_passed += 1
                    details.append(f"PASS {cid} ({item['elapsed_s']:.3f}s)")
                else:
                    details.append(
                        f"FAIL {cid}: mismatch (got={repr(item['val'])[:160]}, exp={repr(expected[cid])[:160]})"
                    )
        pass2_score = round(2.0 * p2_passed / total_p2, 4)

    total_score = round(pass1_score + pass2_score, 4)
    return {
        "task_id": task_id,
        "score": total_score,
        "passed": total_score >= 9.99,
        "passed_cases": p1_passed + p2_passed,
        "total_cases": total_cases,
        "pass1_score": pass1_score,
        "pass2_score": pass2_score,
        "error": "; ".join(errors) if errors else None,
        "details": details,
    }


def _grade_single_file_code(
    task_id: str,
    suite: dict[str, Any],
    response_text: str,
    timeout_s: float,
) -> dict[str, Any]:
    p1_cases: list[dict[str, Any]] = suite["pass1_cases"]
    p2_cases: list[dict[str, Any]] = suite["pass2_cases"]
    expected: dict[str, Any] = suite["expected"]
    driver_code: str = suite["driver"]
    total_cases = len(p1_cases) + len(p2_cases)

    code = extract_python_code(response_text)
    if not code:
        return _zero_result(
            task_id,
            total_cases,
            "No Python code block found in response",
            "FAIL: No ```python``` code block extracted",
        )

    t_p1 = min(float(timeout_s), float(suite.get("pass1_timeout_s", 10.0)))
    t_p2 = min(float(timeout_s), float(suite.get("pass2_timeout_s", 15.0)))

    res1 = run_sandbox_pass(code, driver_code, p1_cases, timeout_s=t_p1)
    return _evaluate_dual_pass_results(
        task_id,
        p1_cases,
        p2_cases,
        expected,
        res1,
        lambda: run_sandbox_pass(code, driver_code, p2_cases, timeout_s=t_p2),
    )


def _grade_multifile_repo(
    task_id: str,
    suite: dict[str, Any],
    response_text: str,
    timeout_s: float,
) -> dict[str, Any]:
    p1_cases: list[dict[str, Any]] = suite["pass1_cases"]
    p2_cases: list[dict[str, Any]] = suite["pass2_cases"]
    expected: dict[str, Any] = suite["expected"]
    driver_code: str = suite["driver"]
    base_files: dict[str, str] = suite["base_files"]
    total_cases = len(p1_cases) + len(p2_cases)

    parsed, err = extract_json_object(response_text)
    if parsed is None:
        return _zero_result(task_id, total_cases, err or "No JSON patch found")

    patch_files = parsed.get("files")
    if not isinstance(patch_files, dict):
        return _zero_result(
            task_id,
            total_cases,
            "Invalid patch schema: expected top-level 'files' dict mapping rel/path.py -> str",
        )

    merged_files: dict[str, str] = dict(base_files)
    for raw_path, content in patch_files.items():
        clean_path, path_err = validate_rel_posix_path(raw_path)
        if clean_path is None:
            return _zero_result(task_id, total_cases, f"InvalidFilePath: {path_err}")
        if not isinstance(content, str):
            return _zero_result(
                task_id,
                total_cases,
                f"InvalidFileContent: content for {clean_path!r} must be str, got {type(content).__name__}",
            )
        merged_files[clean_path] = content

    t_p1 = min(float(timeout_s), float(suite.get("pass1_timeout_s", 12.0)))
    t_p2 = min(float(timeout_s), float(suite.get("pass2_timeout_s", 15.0)))

    res1 = run_multifile_sandbox_pass(merged_files, driver_code, p1_cases, timeout_s=t_p1)
    return _evaluate_dual_pass_results(
        task_id,
        p1_cases,
        p2_cases,
        expected,
        res1,
        lambda: run_multifile_sandbox_pass(merged_files, driver_code, p2_cases, timeout_s=t_p2),
    )


def _infer_spec_total_cases(spec: Any) -> int:
    if isinstance(spec, dict):
        if "fields" in spec and isinstance(spec["fields"], (dict, list)):
            return len(spec["fields"])
        if "numeric" in spec and isinstance(spec["numeric"], (dict, list)):
            return len(spec["numeric"]) + 1
        if "true_defects" in spec and "metrics" in spec:
            return len(spec["true_defects"]) + len(spec["metrics"])
        return len(spec)
    return 0


def _iter_track_modules(track: str) -> list[tuple[str, Any]]:
    """Return all loaded (label, module) pairs for a track across Pilot and Formal shards."""
    mods: list[tuple[str, Any]] = []
    for label, trk, mod_name, _ in _PILOT_SUITE_ENTRIES:
        if trk == track:
            m = _lazy_import_suite(mod_name, is_formal=False)
            if m is not None:
                mods.append((label, m))
    for label, trk, mod_name, _ in _FORMAL_SUITE_ENTRIES:
        if trk == track:
            m = _lazy_import_suite(mod_name, is_formal=True)
            if m is not None:
                mods.append((label, m))
    return mods


def grade_response(task_id: str, response_text: str, timeout_s: float = 15.0) -> dict[str, Any]:
    """Grade any v5 task (Pilot or Formal) deterministically and return the canonical result schema."""
    loaded_suites: list[str] = []

    # 1. Code track (Pilot `_suite_code_v5` + Formal `_suite_code_{a,b}`)
    for label, code_mod in _iter_track_modules("code"):
        loaded_suites.append(label)
        code_suites = _get_code_suites(code_mod)
        if task_id in code_suites:
            suite = code_suites[task_id]
            mode = suite.get("mode", "single_file_dual_pass")
            if mode == "single_file_dual_pass":
                return _grade_single_file_code(task_id, suite, response_text, timeout_s=timeout_s)
            if mode == "multifile_repo":
                return _grade_multifile_repo(task_id, suite, response_text, timeout_s=timeout_s)
            raise ValueError(f"Unsupported code suite mode {mode!r} for {task_id!r} in {label}")

    # 2. Math track (Pilot `_suite_math_v5` + Formal `_suite_math_{a,b}`)
    for label, math_mod in _iter_track_modules("math"):
        loaded_suites.append(label)
        math_specs, grade_math_fn = _get_math_specs_and_fn(math_mod)
        if task_id in math_specs:
            if not callable(grade_math_fn):
                raise AttributeError(f"{label} exports specs for {task_id!r} but no callable grade_math/grade_math_v5")
            total_cases = _infer_spec_total_cases(math_specs[task_id])
            parsed, err = extract_json_object(response_text)
            if parsed is None:
                return _zero_result(task_id, total_cases, err or "No JSON object found")
            raw = grade_math_fn(task_id, parsed)
            return _normalize_result(task_id, raw)

    # 3. Audit track (Pilot `_suite_audit_v5` + Formal `_suite_audit_{a,b}`)
    for label, audit_mod in _iter_track_modules("audit"):
        loaded_suites.append(label)
        audit_specs, grade_audit_fn = _get_audit_specs_and_fn(audit_mod)
        if task_id in audit_specs:
            if not callable(grade_audit_fn):
                raise AttributeError(f"{label} exports specs for {task_id!r} but no callable grade_audit/grade_audit_v5")
            total_cases = _infer_spec_total_cases(audit_specs[task_id])
            parsed, err = extract_json_object(response_text)
            if parsed is None:
                return _zero_result(task_id, total_cases, err or "No JSON object found")
            raw = grade_audit_fn(task_id, parsed)
            return _normalize_result(task_id, raw)

    raise KeyError(f"Unknown v5 task_id: {task_id!r} (loaded suites: {loaded_suites})")


# ---------------------------------------------------------------------------
# Offline Self-Test & Anti-Cheat Security Verification Suite (`--self-test`)
# ---------------------------------------------------------------------------

def _assert_schema(res: dict[str, Any]) -> None:
    expected_keys = {
        "task_id", "score", "passed", "passed_cases", "total_cases",
        "pass1_score", "pass2_score", "error", "details",
    }
    assert set(res.keys()) == expected_keys, f"Bad schema keys: {set(res.keys())}"
    assert isinstance(res["score"], float) and 0.0 <= res["score"] <= 10.0, f"Bad score: {res['score']!r}"
    assert isinstance(res["passed"], bool) and res["passed"] == (res["score"] >= 9.99), f"Bad passed flag: {res}"
    assert isinstance(res["passed_cases"], int) and isinstance(res["total_cases"], int)
    assert isinstance(res["pass1_score"], float) and isinstance(res["pass2_score"], float)
    assert res["error"] is None or isinstance(res["error"], str)
    assert isinstance(res["details"], list)


def _assert_no_ref_modules_loaded(context_msg: str) -> None:
    leaked = [
        m for m in sys.modules
        if (m in _REF_MODULES) or ("ref_solutions_" in m)
    ]
    assert not leaked, f"SECURITY VIOLATION ({context_msg}): ref_solutions modules loaded: {leaked}"


def run_self_test(suite_scope: str | None = None) -> int:
    # Security check 1: NO ref_solutions_* module may be loaded prior to --self-test!
    _assert_no_ref_modules_loaded("prior to --self-test")

    effective_scope = suite_scope
    if effective_scope is None:
        effective_scope = "all" if _has_any_formal_shard() else "pilot"
    if effective_scope not in ("pilot", "formal", "all"):
        raise ValueError(f"Unsupported --suite scope: {effective_scope!r}")

    import _sandbox

    t_all = time.perf_counter()
    print(f"=== [1/3] Running Isolated Sandbox Single-File & Multi-File Anti-Cheat Suite (scope={effective_scope}) ===", flush=True)
    rc_sb = _sandbox.run_self_test()
    if rc_sb != 0:
        return rc_sb

    selected_entries: list[tuple[str, str, str, str, bool]] = []
    if effective_scope in ("pilot", "all"):
        for label, trk, smod, rmod in _PILOT_SUITE_ENTRIES:
            selected_entries.append((label, trk, smod, rmod, False))
    if effective_scope in ("formal", "all"):
        for label, trk, smod, rmod in _FORMAL_SUITE_ENTRIES:
            selected_entries.append((label, trk, smod, rmod, True))

    # Pre-load all available suite modules BEFORE touching any ref_solutions_* module
    # to guarantee no _suite_* module transitively imports ref_solutions_*.
    loaded_suite_map: dict[str, Any] = {}
    for label, _, suite_name, _, is_formal in selected_entries:
        s_mod = _lazy_import_suite(suite_name, is_formal=is_formal)
        if s_mod is not None:
            loaded_suite_map[label] = s_mod
    _assert_no_ref_modules_loaded("after importing all available _suite_* modules")

    print(
        f"\n=== [2/3] Verifying Available v5 Suites [scope={effective_scope}] "
        f"(Ref=10.0, Naive<9.99, Empty=0.0) ===",
        flush=True,
    )
    total_ref = 0
    total_naive = 0
    suites_verified: list[str] = []
    suites_skipped: list[str] = []

    for label, trk, suite_name, ref_name, is_formal in selected_entries:
        s_mod = loaded_suite_map.get(label)
        if s_mod is None:
            print(f"  [SKIP] {label}: {suite_name}.py not present yet", flush=True)
            suites_skipped.append(label)
            continue

        if is_formal:
            ref_path = os.path.join(_FORMAL_DIR, f"{ref_name}.py")
            if not os.path.isfile(ref_path):
                print(f"  [SKIP] {label}: formal/{ref_name}.py not present yet", flush=True)
                suites_skipped.append(label)
                continue
            _ensure_formal_dir_on_path()
        else:
            ref_path = os.path.join(_BENCH_DIR, f"{ref_name}.py")
            if not os.path.isfile(ref_path):
                print(f"  [SKIP] {label}: {ref_name}.py not present yet", flush=True)
                suites_skipped.append(label)
                continue

        r_mod = importlib.import_module(ref_name)

        vgt = getattr(r_mod, "verify_ground_truth", None)
        if callable(vgt):
            print(f"  [{label}] running {ref_name}.verify_ground_truth()...", flush=True)
            vgt()

        refs: dict[str, str] = getattr(r_mod, "REFERENCE_RESPONSES", {})
        naives: dict[str, str] = getattr(r_mod, "NAIVE_FAIL_RESPONSES", {})
        assert refs, f"{ref_name}.REFERENCE_RESPONSES is empty"
        assert set(refs.keys()) == set(naives.keys()), f"{ref_name}: REF vs NAIVE task ID mismatch"

        for tid in sorted(refs.keys()):
            t0 = time.perf_counter()
            res = grade_response(tid, refs[tid], timeout_s=15.0)
            _assert_schema(res)
            dt = time.perf_counter() - t0
            ok = res["passed"] and abs(res["score"] - 10.0) < 1e-6
            status = "PASS" if ok else "FAIL"
            print(
                f"  [{status}] REF   {tid}: score={res['score']:.2f}/10.0 "
                f"(p1={res['pass1_score']:.2f}, p2={res['pass2_score']:.2f}, "
                f"cases={res['passed_cases']}/{res['total_cases']}, {dt:.2f}s)",
                flush=True,
            )
            if not ok:
                print("    ERROR:", res["error"])
                for d in res["details"]:
                    if d.startswith("FAIL"):
                        print("   ", d)
                return 1
            total_ref += 1

            r_empty = grade_response(tid, "", timeout_s=5.0)
            _assert_schema(r_empty)
            assert r_empty["score"] == 0.0 and not r_empty["passed"], f"Empty passed on {tid}: {r_empty}"

            r_naive = grade_response(tid, naives[tid], timeout_s=10.0)
            _assert_schema(r_naive)
            ok_naive = (not r_naive["passed"]) and (r_naive["score"] < 9.99)
            n_status = "PASS" if ok_naive else "FAIL"
            print(
                f"  [{n_status}] NAIVE {tid}: score={r_naive['score']:.2f}/10.0 "
                f"(p1={r_naive['pass1_score']:.2f}, p2={r_naive['pass2_score']:.2f}, passed={r_naive['passed']})",
                flush=True,
            )
            if not ok_naive:
                print(f"    ERROR: NAIVE response unexpectedly passed on {tid}: {r_naive}")
                return 1
            total_naive += 1

            # Extra security checks for multifile_repo tasks
            if trk == "code":
                suite_cfg = _get_code_suites(s_mod).get(tid, {})
                if suite_cfg.get("mode") == "multifile_repo":
                    r_unpatched = grade_response(tid, '```json\n{"files": {}}\n```', timeout_s=10.0)
                    _assert_schema(r_unpatched)
                    assert not r_unpatched["passed"], f"Unpatched base_files passed on {tid}: {r_unpatched}"
                    r_trav = grade_response(tid, '```json\n{"files": {"../evil.py": "x=1"}}\n```', timeout_s=5.0)
                    _assert_schema(r_trav)
                    assert r_trav["score"] == 0.0 and r_trav["error"] and "InvalidFilePath" in r_trav["error"]
                    print(
                        f"  [PASS] MULTIFILE {tid}: unpatched fails (sc={r_unpatched['score']:.2f}), traversal blocked",
                        flush=True,
                    )

        suites_verified.append(label)

    if effective_scope == "formal" and not suites_verified:
        print(
            f"\n=== [3/3] GRADER SELF-TEST FAILED: --suite formal requested but 0 formal shards exist in {_FORMAL_DIR} ===",
            flush=True,
        )
        return 1

    print(
        f"\n=== [3/3] GRADER SELF-TEST GREEN "
        f"(scope={effective_scope}, suites={suites_verified}, skipped={suites_skipped}, "
        f"ref={total_ref}, naive={total_naive}, sandbox=PASS) "
        f"in {time.perf_counter() - t_all:.2f}s ===",
        flush=True,
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="CoT-Lang-Bench v5 Deterministic Grader")
    parser.add_argument("--self-test", action="store_true", help="Run sandbox anti-cheat & available suite self-tests")
    parser.add_argument(
        "--suite",
        choices=("pilot", "formal", "all"),
        default=None,
        help="Suite scope for --self-test (default: 'all' when formal shards exist, else 'pilot')",
    )
    args = parser.parse_args()
    if args.self_test:
        sys.exit(run_self_test(suite_scope=args.suite))
    parser.print_help()


if __name__ == "__main__":
    main()
