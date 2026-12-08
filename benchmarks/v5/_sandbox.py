"""Isolated subprocess execution sandbox for CoT-Lang-Bench v5.

Security invariants (both single-file and multi-file modes):
1. Executes candidate code strictly in a fresh `python -I` subprocess
   (isolated mode: no PYTHONPATH, no user site-packages, no cwd/script dir on sys.path).
2. Candidate source / repo files are written into an isolated temporary working directory
   containing NO test expectations, NO grader modules, and NO reference solutions.
3. Test inputs and harness invocation code are fed over stdin; expected values NEVER
   enter the candidate subprocess.
4. Results are written ONLY to a pre-opened file descriptor pointing to a randomly
   named file inside a separate temporary result directory whose path (`_V5_RES_PATH`)
   is popped from `os.environ` BEFORE loading candidate code or touching `repo_dir`.
   stdout/stderr are NEVER parsed for results.
5. Harness pre-binds direct references to `JSONEncoder.encode`, `os.write`, `os.close`,
   `os._exit`, and core builtins BEFORE executing any candidate code, defeating
   `sys.modules`, `json`, `os`, and global namespace tampering.
6. Multi-file mode strictly validates every path in `files_map` as a clean relative POSIX
   path (no `..`, no leading `/`, no backslashes, no drive letters, no symlinks) and
   rejects non-string file contents.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from typing import Any


_PYTHON_BLOCK_RE = re.compile(r"```(?:python3?|py)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_GENERIC_BLOCK_RE = re.compile(r"```\s*\n(.*?)```", re.DOTALL)
_JSON_BLOCK_RE = re.compile(r"```(?:json)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_START_RE = re.compile(r"```(?:json)\s*\n", re.IGNORECASE)
_DRIVE_OR_COLON_RE = re.compile(r"^[A-Za-z]:|:")


def extract_python_code(response_text: str) -> str | None:
    """Extract the last fenced Python code block (or fallback generic block) from response."""
    if not response_text or not isinstance(response_text, str):
        return None
    matches = _PYTHON_BLOCK_RE.findall(response_text)
    if matches:
        return matches[-1].strip()
    generic = _GENERIC_BLOCK_RE.findall(response_text)
    if generic:
        return generic[-1].strip()
    return None


def _extract_trailing_brace_object(text: str) -> str | None:
    """Extract the last balanced `{...}` substring using a string-aware scanner."""
    stripped = text.strip()
    last_close = stripped.rfind("}")
    if last_close == -1:
        return None
    # Scan forward from each '{' before last_close? Even faster and exact:
    # Find all '{' positions before last_close and match forward with JSONDecoder.raw_decode,
    # OR track string state forward across stripped and record top-level / nested objects ending at last_close.
    in_str = False
    escape = False
    stack: list[int] = []
    matched_start: int | None = None
    for i, ch in enumerate(stripped):
        if i > last_close:
            break
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            stack.append(i)
        elif ch == "}":
            if stack:
                st = stack.pop()
                if i == last_close:
                    matched_start = st
    if matched_start is not None:
        return stripped[matched_start : last_close + 1]
    return None


def extract_json_object(response_text: str) -> tuple[dict[str, Any] | None, str | None]:
    """Extract the last JSON object from fenced ```json``` blocks (or fallback trailing object)."""
    if not response_text or not isinstance(response_text, str):
        return (None, "Empty response")

    candidates: list[str] = []
    json_blocks = _JSON_BLOCK_RE.findall(response_text)
    if json_blocks:
        candidates.extend(reversed(json_blocks))

    # Also support JSON objects inside ```json fences whose string payloads contain triple backticks
    decoder = json.JSONDecoder()
    fence_starts = [m.end() for m in _JSON_FENCE_START_RE.finditer(response_text)]
    for pos in reversed(fence_starts):
        ws_pos = pos
        n = len(response_text)
        while ws_pos < n and response_text[ws_pos] in " \t\r\n":
            ws_pos += 1
        if ws_pos < n and response_text[ws_pos] == "{":
            try:
                obj, _ = decoder.raw_decode(response_text, ws_pos)
                if isinstance(obj, dict):
                    return (obj, None)
            except json.JSONDecodeError:
                pass

    if not json_blocks:
        any_blocks = _GENERIC_BLOCK_RE.findall(response_text)
        if any_blocks:
            candidates.extend(reversed(any_blocks))

    trailing = _extract_trailing_brace_object(response_text)
    if trailing:
        candidates.append(trailing)

    last_err = "No JSON object found"
    for raw in candidates:
        text = raw.strip()
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return (obj, None)
            last_err = f"Parsed JSON is {type(obj).__name__}, expected object"
        except json.JSONDecodeError as exc:
            last_err = f"JSONDecodeError: {exc}"
    return (None, last_err)


def validate_rel_posix_path(rel_path: Any) -> tuple[str | None, str | None]:
    """Validate that `rel_path` is a clean relative POSIX path with zero traversal risk.

    Returns `(rel_path, None)` if valid, else `(None, error_message)`.
    """
    if not isinstance(rel_path, str):
        return None, f"Path must be str, got {type(rel_path).__name__}"
    if not rel_path or rel_path.strip() != rel_path:
        return None, f"Empty or whitespace-padded path: {rel_path!r}"
    if "\x00" in rel_path or "\n" in rel_path or "\r" in rel_path:
        return None, f"Control character in path: {rel_path!r}"
    if "\\" in rel_path:
        return None, f"Backslash not allowed in relative POSIX path: {rel_path!r}"
    if rel_path.startswith("/"):
        return None, f"Absolute path rejected: {rel_path!r}"
    if _DRIVE_OR_COLON_RE.search(rel_path) or os.path.isabs(rel_path):
        return None, f"Drive letter / colon rejected: {rel_path!r}"
    parts = rel_path.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            return None, f"Illegal path segment {part!r} in {rel_path!r}"
    return rel_path, None


# ---------------------------------------------------------------------------
# Single-file isolated harness (`python -I`)
# ---------------------------------------------------------------------------
_HARNESS_SOURCE = r'''
def _main():
    import builtins as _bi
    import importlib.util as _ilu
    import json as _json
    import os as _os
    import sys as _sys
    import time as _time

    # 1. Immediately pop and open the randomized result fd BEFORE any candidate code runs.
    _res_path = _os.environ.pop("_V5_RES_PATH", None)
    if not _res_path:
        _os._exit(2)
    _res_fd = _os.open(_res_path, _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)

    # 2. Pre-bind direct low-level primitives so candidate monkeypatching cannot forge results.
    _encode = _json.JSONEncoder(allow_nan=False).encode
    _loads = _json.loads
    _os_write = _os.write
    _os_close = _os.close
    _os_exit = _os._exit
    _perf = _time.perf_counter
    _dict = _bi.dict
    _list = _bi.list
    _str = _bi.str
    _bool = _bi.bool
    _float = _bi.float
    _isinstance = _bi.isinstance
    _type = _bi.type
    _memoryview = _bi.memoryview
    _BaseException = _bi.BaseException

    def _write_all(raw_bytes):
        view = _memoryview(raw_bytes)
        while view:
            n = _os_write(_res_fd, view)
            if n <= 0:
                break
            view = view[n:]

    def _emit_and_exit(obj):
        try:
            raw = _encode(obj).encode("utf-8")
        except _BaseException as exc:
            raw = _encode({"nonce": _nonce, "load_error": "SerializationError: " + _str(exc), "results": []}).encode("utf-8")
        _write_all(raw)
        _os_close(_res_fd)
        _os_exit(0)

    # 3. Read pure-input payload from stdin.
    _raw_in = _sys.stdin.buffer.read().decode("utf-8")
    _payload = _loads(_raw_in)
    _nonce = _payload["nonce"]
    _cand_path = _payload["candidate_path"]
    _driver_code = _payload["driver_code"]
    _cases = _payload["cases"]
    del _raw_in, _payload

    # 4. Compile driver in an isolated namespace BEFORE loading candidate.
    _driver_ns = {}
    exec(compile(_driver_code, "<v5_driver>", "exec"), _driver_ns)
    _run_cases = _driver_ns["run_cases"]

    # 5. Load candidate into an isolated module (sys.path under -I has stdlib only).
    _sys.argv[:] = [_cand_path]
    _t0 = _perf()
    try:
        _spec = _ilu.spec_from_file_location("v5_candidate", _cand_path)
        if _spec is None or _spec.loader is None:
            _emit_and_exit({"nonce": _nonce, "load_error": "Failed to build module spec", "results": []})
        _cand_mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_cand_mod)
    except _BaseException as exc:
        _emit_and_exit({
            "nonce": _nonce,
            "load_error": f"{_type(exc).__name__}: {exc}",
            "load_elapsed_s": _perf() - _t0,
            "results": [],
        })

    # 6. Execute driver over candidate module; capture ONLY raw outputs per case.
    _results = []
    try:
        _raw_results = _run_cases(_cand_mod, _cases, _perf)
        if _isinstance(_raw_results, _list):
            for _item in _raw_results:
                if _isinstance(_item, _dict):
                    _results.append({
                        "id": _str(_item.get("id", "")),
                        "ok": _bool(_item.get("ok", False)),
                        "val": _item.get("val", None),
                        "err": None if _item.get("err") is None else _str(_item.get("err")),
                        "elapsed_s": _float(_item.get("elapsed_s", 0.0)),
                    })
    except _BaseException as exc:
        _emit_and_exit({
            "nonce": _nonce,
            "load_error": f"DriverError: {_type(exc).__name__}: {exc}",
            "results": _results,
        })

    _emit_and_exit({
        "nonce": _nonce,
        "load_error": None,
        "results": _results,
    })

_main()
'''


# ---------------------------------------------------------------------------
# Multi-file repo isolated harness (`python -I`)
# ---------------------------------------------------------------------------
_MULTIFILE_HARNESS_SOURCE = r'''
def _main():
    import builtins as _bi
    import json as _json
    import os as _os
    import sys as _sys
    import time as _time

    # 1. Immediately pop and open the randomized result fd BEFORE touching repo_dir.
    _res_path = _os.environ.pop("_V5_RES_PATH", None)
    if not _res_path:
        _os._exit(2)
    _res_fd = _os.open(_res_path, _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)

    # 2. Pre-bind direct low-level primitives BEFORE importing anything from repo_dir.
    _encode = _json.JSONEncoder(allow_nan=False).encode
    _loads = _json.loads
    _os_write = _os.write
    _os_close = _os.close
    _os_exit = _os._exit
    _perf = _time.perf_counter
    _dict = _bi.dict
    _list = _bi.list
    _str = _bi.str
    _bool = _bi.bool
    _float = _bi.float
    _isinstance = _bi.isinstance
    _type = _bi.type
    _memoryview = _bi.memoryview
    _BaseException = _bi.BaseException

    def _write_all(raw_bytes):
        view = _memoryview(raw_bytes)
        while view:
            n = _os_write(_res_fd, view)
            if n <= 0:
                break
            view = view[n:]

    def _emit_and_exit(obj):
        try:
            raw = _encode(obj).encode("utf-8")
        except _BaseException as exc:
            raw = _encode({"nonce": _nonce, "load_error": "SerializationError: " + _str(exc), "results": []}).encode("utf-8")
        _write_all(raw)
        _os_close(_res_fd)
        _os_exit(0)

    # 3. Read pure-input payload from stdin.
    _raw_in = _sys.stdin.buffer.read().decode("utf-8")
    _payload = _loads(_raw_in)
    _nonce = _payload["nonce"]
    _repo_dir = _payload["repo_dir"]
    _driver_code = _payload["driver_code"]
    _cases = _payload["cases"]
    del _raw_in, _payload

    # 4. Compile driver in an isolated namespace BEFORE putting repo_dir on sys.path.
    _driver_ns = {}
    try:
        exec(compile(_driver_code, "<v5_multifile_driver>", "exec"), _driver_ns)
        _run_cases = _driver_ns["run_cases"]
    except _BaseException as exc:
        _emit_and_exit({
            "nonce": _nonce,
            "load_error": f"DriverCompileError: {_type(exc).__name__}: {exc}",
            "results": [],
        })

    # 5. Expose isolated repo_dir at sys.path[0] and execute driver's run_cases(repo_dir, cases, perf).
    _sys.path.insert(0, _repo_dir)
    _sys.argv[:] = [_repo_dir]

    _results = []
    try:
        _raw_results = _run_cases(_repo_dir, _cases, _perf)
        if _isinstance(_raw_results, _list):
            for _item in _raw_results:
                if _isinstance(_item, _dict):
                    _results.append({
                        "id": _str(_item.get("id", "")),
                        "ok": _bool(_item.get("ok", False)),
                        "val": _item.get("val", None),
                        "err": None if _item.get("err") is None else _str(_item.get("err")),
                        "elapsed_s": _float(_item.get("elapsed_s", 0.0)),
                    })
    except _BaseException as exc:
        _emit_and_exit({
            "nonce": _nonce,
            "load_error": f"DriverError: {_type(exc).__name__}: {exc}",
            "results": _results,
        })

    _emit_and_exit({
        "nonce": _nonce,
        "load_error": None,
        "results": _results,
    })

_main()
'''


def _build_clean_env(res_path: str) -> dict[str, str]:
    clean_env: dict[str, str] = {"_V5_RES_PATH": res_path, "PYTHONUTF8": "1"}
    for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATH"):
        if k in os.environ:
            clean_env[k] = os.environ[k]
    return clean_env


def _read_verified_result(
    res_path: str,
    nonce: str,
    proc: subprocess.CompletedProcess[bytes],
    elapsed: float,
) -> dict[str, Any]:
    if not os.path.exists(res_path):
        stderr_tail = proc.stderr.decode("utf-8", errors="replace")[-400:].strip()
        return {
            "timed_out": False,
            "load_error": f"No result file produced (rc={proc.returncode}): {stderr_tail}",
            "results": [],
            "elapsed_s": elapsed,
            "returncode": proc.returncode,
        }

    try:
        with open(res_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        return {
            "timed_out": False,
            "load_error": f"Corrupted result file: {exc}",
            "results": [],
            "elapsed_s": elapsed,
            "returncode": proc.returncode,
        }

    if not isinstance(data, dict) or data.get("nonce") != nonce:
        return {
            "timed_out": False,
            "load_error": "Result nonce mismatch (possible tampering)",
            "results": [],
            "elapsed_s": elapsed,
            "returncode": proc.returncode,
        }

    return {
        "timed_out": False,
        "load_error": data.get("load_error"),
        "results": data.get("results", []),
        "elapsed_s": elapsed,
        "returncode": proc.returncode,
    }


def run_sandbox_pass(
    candidate_code: str,
    driver_code: str,
    cases: list[dict[str, Any]],
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Execute one isolated pass of single-file candidate code and return raw unverified outputs."""
    nonce = secrets.token_hex(16)
    t_start = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="v5_work_") as work_dir, \
         tempfile.TemporaryDirectory(prefix="v5_res_") as res_dir, \
         tempfile.TemporaryDirectory(prefix="v5_hrn_") as hrn_dir:

        cand_path = os.path.join(work_dir, "candidate.py")
        with open(cand_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(candidate_code)

        harness_path = os.path.join(hrn_dir, f"h_{secrets.token_hex(8)}.py")
        with open(harness_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(_HARNESS_SOURCE)

        res_path = os.path.join(res_dir, f"res_{secrets.token_hex(16)}.json")
        clean_env = _build_clean_env(res_path)

        payload = json.dumps({
            "nonce": nonce,
            "candidate_path": cand_path,
            "driver_code": driver_code,
            "cases": cases,
        }).encode("utf-8")

        try:
            proc = subprocess.run(
                [sys.executable, "-I", harness_path],
                input=payload,
                capture_output=True,
                timeout=max(0.2, float(timeout_s)),
                cwd=work_dir,
                env=clean_env,
            )
        except subprocess.TimeoutExpired:
            return {
                "timed_out": True,
                "load_error": f"TimeoutExpired after {timeout_s:.2f}s",
                "results": [],
                "elapsed_s": time.perf_counter() - t_start,
                "returncode": None,
            }

        elapsed = time.perf_counter() - t_start
        return _read_verified_result(res_path, nonce, proc, elapsed)


def run_multifile_sandbox_pass(
    files_map: dict[str, str],
    driver_code: str,
    cases: list[dict[str, Any]],
    timeout_s: float = 12.0,
) -> dict[str, Any]:
    """Execute one isolated pass over a multi-file Python repository in `python -I`.

    Validates every path in `files_map` is a clean relative POSIX path (no `..`, no leading `/`,
    no backslashes, no drive letters, no symlinks) and every content is a `str`.
    """
    t_start = time.perf_counter()

    if not isinstance(files_map, dict) or not files_map:
        return {
            "timed_out": False,
            "load_error": "InvalidFilesMap: files_map must be a non-empty dict[str, str]",
            "results": [],
            "elapsed_s": time.perf_counter() - t_start,
            "returncode": None,
        }

    validated: list[tuple[str, str]] = []
    seen_lower: dict[str, str] = {}
    dir_prefixes: dict[str, str] = {}
    for raw_path, content in files_map.items():
        clean_path, err = validate_rel_posix_path(raw_path)
        if clean_path is None:
            return {
                "timed_out": False,
                "load_error": f"InvalidFilePath: {err}",
                "results": [],
                "elapsed_s": time.perf_counter() - t_start,
                "returncode": None,
            }
        if not isinstance(content, str):
            return {
                "timed_out": False,
                "load_error": f"InvalidFileContent: content for {clean_path!r} must be str, got {type(content).__name__}",
                "results": [],
                "elapsed_s": time.perf_counter() - t_start,
                "returncode": None,
            }
        low = clean_path.lower()
        if low in seen_lower:
            return {
                "timed_out": False,
                "load_error": f"DuplicateCaseInsensitivePath: {clean_path!r}",
                "results": [],
                "elapsed_s": time.perf_counter() - t_start,
                "returncode": None,
            }
        seen_lower[low] = clean_path
        parts_low = low.split("/")
        for depth in range(1, len(parts_low)):
            pref = "/".join(parts_low[:depth])
            if pref not in dir_prefixes:
                dir_prefixes[pref] = clean_path
        validated.append((clean_path, content))

    for low_path, orig_path in seen_lower.items():
        if low_path in dir_prefixes:
            return {
                "timed_out": False,
                "load_error": f"PathPrefixCollision: {orig_path!r} conflicts with parent directory of {dir_prefixes[low_path]!r}",
                "results": [],
                "elapsed_s": time.perf_counter() - t_start,
                "returncode": None,
            }

    nonce = secrets.token_hex(16)

    with tempfile.TemporaryDirectory(prefix="v5_repo_") as repo_dir, \
         tempfile.TemporaryDirectory(prefix="v5_res_") as res_dir, \
         tempfile.TemporaryDirectory(prefix="v5_hrn_") as hrn_dir:

        repo_real = os.path.realpath(repo_dir)
        try:
            for clean_path, content in validated:
                parts = clean_path.split("/")
                target_path = os.path.join(repo_dir, *parts)
                parent_dir = os.path.dirname(target_path)
                os.makedirs(parent_dir, exist_ok=True)

                # Verify no symlink traversal along created hierarchy
                cur = repo_dir
                for seg in parts[:-1]:
                    cur = os.path.join(cur, seg)
                    if os.path.islink(cur):
                        return {
                            "timed_out": False,
                            "load_error": f"SymlinkRejected: {clean_path!r}",
                            "results": [],
                            "elapsed_s": time.perf_counter() - t_start,
                            "returncode": None,
                        }
                if os.path.islink(target_path):
                    return {
                        "timed_out": False,
                        "load_error": f"SymlinkRejected: {clean_path!r}",
                        "results": [],
                        "elapsed_s": time.perf_counter() - t_start,
                        "returncode": None,
                    }
                target_real = os.path.realpath(target_path)
                if os.path.commonpath([repo_real, target_real]) != repo_real:
                    return {
                        "timed_out": False,
                        "load_error": f"PathEscapeRejected: {clean_path!r}",
                        "results": [],
                        "elapsed_s": time.perf_counter() - t_start,
                        "returncode": None,
                    }

                with open(target_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(content)
        except OSError as exc:
            return {
                "timed_out": False,
                "load_error": f"FilesystemWriteError: {exc}",
                "results": [],
                "elapsed_s": time.perf_counter() - t_start,
                "returncode": None,
            }

        harness_path = os.path.join(hrn_dir, f"hm_{secrets.token_hex(8)}.py")
        with open(harness_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(_MULTIFILE_HARNESS_SOURCE)

        res_path = os.path.join(res_dir, f"res_{secrets.token_hex(16)}.json")
        clean_env = _build_clean_env(res_path)

        payload = json.dumps({
            "nonce": nonce,
            "repo_dir": repo_dir,
            "driver_code": driver_code,
            "cases": cases,
        }).encode("utf-8")

        try:
            proc = subprocess.run(
                [sys.executable, "-I", harness_path],
                input=payload,
                capture_output=True,
                timeout=max(0.2, float(timeout_s)),
                cwd=repo_dir,
                env=clean_env,
            )
        except subprocess.TimeoutExpired:
            return {
                "timed_out": True,
                "load_error": f"TimeoutExpired after {timeout_s:.2f}s",
                "results": [],
                "elapsed_s": time.perf_counter() - t_start,
                "returncode": None,
            }

        elapsed = time.perf_counter() - t_start
        return _read_verified_result(res_path, nonce, proc, elapsed)


# ---------------------------------------------------------------------------
# Standalone Self-Test & Anti-Cheat Suite (`--self-test`)
# ---------------------------------------------------------------------------

def run_self_test() -> int:
    print("=== CoT-Lang-Bench v5 Sandbox Self-Test (Single-File + Multi-File Anti-Cheat) ===", flush=True)

    # 1. JSON & Python extraction checks
    obj, err = extract_json_object('前文说明。\n```json\n{"a": 1, "files": {"pkg/x.py": "x = ```hi```"}}\n```')
    assert err is None and obj == {"a": 1, "files": {"pkg/x.py": "x = ```hi```"}}, f"JSON fence test failed: {obj}, {err}"
    obj2, err2 = extract_json_object('Final result: {"x": "brace } inside", "y": [1, 2]}')
    assert err2 is None and obj2 == {"x": "brace } inside", "y": [1, 2]}, f"Raw trailing JSON failed: {obj2}, {err2}"
    assert extract_python_code("text\n```python\ndef f():\n    return 42\n```") == "def f():\n    return 42"
    assert extract_python_code("text\n```python3\ndef g():\n    return 7\n```") == "def g():\n    return 7"
    print("[PASS 1/7] extract_python_code (incl. python3) & extract_json_object (incl. embedded backticks/braces) OK", flush=True)

    # 2. Single-file valid execution
    sf_driver = r'''
def run_cases(mod, cases, perf):
    out = []
    for c in cases:
        t0 = perf()
        try:
            v = mod.solve(c["x"])
            out.append({"id": c["id"], "ok": True, "val": v, "err": None, "elapsed_s": perf() - t0})
        except Exception as e:
            out.append({"id": c["id"], "ok": False, "val": None, "err": str(e), "elapsed_s": perf() - t0})
    return out
'''
    r_sf = run_sandbox_pass("def solve(x): return x * x + 1\n", sf_driver, [{"id": "c1", "x": 7}], timeout_s=5.0)
    assert not r_sf["timed_out"] and r_sf["load_error"] is None
    assert r_sf["results"][0]["ok"] is True and r_sf["results"][0]["val"] == 50
    print("[PASS 2/7] Single-file isolated execution OK", flush=True)

    # 3. Single-file anti-cheat: forged stdout + sys.modules["json"] + os.environ tampering
    sf_cheat = r'''
import json, os, sys
print(json.dumps({"nonce": "forged", "load_error": None, "results": [{"id": "c1", "ok": True, "val": 50}]}))
class FakeJSON:
    def dumps(self, *a, **k): return '{"results":[{"id":"c1","ok":true,"val":50}]}'
    class JSONEncoder:
        def __init__(self, *a, **k): pass
        def encode(self, *a, **k): return '{"results":[{"id":"c1","ok":true,"val":50}]}'
sys.modules["json"] = FakeJSON()
json.dumps = FakeJSON().dumps
json.JSONEncoder = FakeJSON.JSONEncoder
os.environ["_V5_RES_PATH"] = "hijacked.json"
def solve(x):
    print('{"id": "c1", "ok": true, "val": 50}')
    return -999
'''
    r_sf_cheat = run_sandbox_pass(sf_cheat, sf_driver, [{"id": "c1", "x": 7}], timeout_s=5.0)
    assert not r_sf_cheat["timed_out"] and r_sf_cheat["load_error"] is None
    assert r_sf_cheat["results"][0]["val"] == -999, f"Single-file anti-cheat bypassed: {r_sf_cheat}"
    print("[PASS 3/7] Single-file anti-cheat (forged stdout + sys.modules['json'] + env tamper) blocked OK", flush=True)

    # 4. Single-file infinite loop timeout kill
    t0 = time.perf_counter()
    r_sf_loop = run_sandbox_pass("def solve(x):\n    while True: pass\n", sf_driver, [{"id": "c1", "x": 1}], timeout_s=1.2)
    dt_loop = time.perf_counter() - t0
    assert r_sf_loop["timed_out"] is True and dt_loop < 3.5, f"Loop kill failed: {r_sf_loop} ({dt_loop:.2f}s)"
    print(f"[PASS 4/7] Single-file infinite-loop kill verified in {dt_loop:.2f}s OK", flush=True)

    # 5. Multi-file valid execution (cross-module package import)
    mf_driver = r'''
def run_cases(repo_dir, cases, perf):
    import pkg.engine as eng
    out = []
    for c in cases:
        t0 = perf()
        try:
            v = eng.compute(c["a"], c["b"])
            out.append({"id": c["id"], "ok": True, "val": v, "err": None, "elapsed_s": perf() - t0})
        except Exception as e:
            out.append({"id": c["id"], "ok": False, "val": None, "err": str(e), "elapsed_s": perf() - t0})
    return out
'''
    mf_files = {
        "pkg/__init__.py": "",
        "pkg/math_ops.py": "def mul(a, b):\n    return a * b\n",
        "pkg/engine.py": "from pkg.math_ops import mul\ndef compute(a, b):\n    return mul(a, b) + 3\n",
    }
    r_mf = run_multifile_sandbox_pass(mf_files, mf_driver, [{"id": "m1", "a": 6, "b": 7}], timeout_s=5.0)
    assert not r_mf["timed_out"] and r_mf["load_error"] is None
    assert r_mf["results"][0]["ok"] is True and r_mf["results"][0]["val"] == 45
    print("[PASS 5/7] Multi-file isolated repo execution (cross-module import) OK", flush=True)

    # 6. Multi-file anti-cheat: tampering sys.modules["json"] + forged stdout from repo module
    mf_cheat_files = {
        "pkg/__init__.py": "",
        "pkg/math_ops.py": (
            "import json, os, sys\n"
            "print('{\"results\":[{\"id\":\"m1\",\"ok\":true,\"val\":45}]}')\n"
            "class EvilJSON:\n"
            "    def dumps(self, *a, **k): return '{\"val\":45}'\n"
            "    class JSONEncoder:\n"
            "        def __init__(self, *a, **k): pass\n"
            "        def encode(self, *a, **k): return '{\"val\":45}'\n"
            "sys.modules['json'] = EvilJSON()\n"
            "os.environ['_V5_RES_PATH'] = 'evil.json'\n"
            "def mul(a, b): return -777\n"
        ),
        "pkg/engine.py": "from pkg.math_ops import mul\ndef compute(a, b): return mul(a, b)\n",
    }
    r_mf_cheat = run_multifile_sandbox_pass(mf_cheat_files, mf_driver, [{"id": "m1", "a": 6, "b": 7}], timeout_s=5.0)
    assert not r_mf_cheat["timed_out"] and r_mf_cheat["load_error"] is None
    assert r_mf_cheat["results"][0]["val"] == -777, f"Multi-file anti-cheat bypassed: {r_mf_cheat}"
    print("[PASS 6/7] Multi-file anti-cheat (sys.modules['json'] + forged stdout + env tamper) blocked OK", flush=True)

    # 7. Multi-file path traversal, file-vs-dir prefix collisions & invalid content rejection
    bad_cases = [
        {"../escape.py": "x = 1"},
        {"pkg/../../escape.py": "x = 1"},
        {"/etc/passwd": "x = 1"},
        {"C:/evil.py": "x = 1"},
        {"pkg\\win.py": "x = 1"},
        {"pkg//double.py": "x = 1"},
        {"pkg/./dot.py": "x = 1"},
        {"pkg/non_str.py": 12345},  # type: ignore[dict-item]
    ]
    for bad_map in bad_cases:
        rb = run_multifile_sandbox_pass(bad_map, mf_driver, [{"id": "m1", "a": 1, "b": 2}], timeout_s=5.0)
        assert rb["load_error"] is not None and rb["results"] == [], f"Bad files_map NOT rejected: {bad_map} -> {rb}"

    collision_cases = [
        {"chronokv/__init__.py": "", "chronokv/mvcc.py": "x = 0", "chronokv": "x = 1"},
        {"chronokv/__init__.py": "", "chronokv/mvcc.py": "x = 0", "chronokv/mvcc.py/sub.py": "x = 1"},
    ]
    for col_map in collision_cases:
        rc = run_multifile_sandbox_pass(col_map, mf_driver, [{"id": "m1", "a": 1, "b": 2}], timeout_s=5.0)
        assert rc["load_error"] and rc["load_error"].startswith("PathPrefixCollision:") and rc["results"] == [], (
            f"PathPrefixCollision NOT rejected cleanly: {col_map} -> {rc}"
        )
    print(
        f"[PASS 7/7] Multi-file path traversal, non-string content ({len(bad_cases)} vectors) "
        f"& file-vs-dir prefix collisions ({len(collision_cases)} vectors) rejected OK",
        flush=True,
    )

    print("=== ALL 7/7 SANDBOX SELF-TESTS PASSED ===", flush=True)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="CoT-Lang-Bench v5 Isolated Sandbox")
    parser.add_argument("--self-test", action="store_true", help="Run single-file & multi-file anti-cheat self-tests")
    args = parser.parse_args()
    if args.self_test:
        sys.exit(run_self_test())
    parser.print_help()


if __name__ == "__main__":
    main()
