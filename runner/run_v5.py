#!/usr/bin/env python3
r"""
CoT-Lang-Bench v5 Streaming Benchmark Runner, White-Box Telemetry & EN Pilot Calibrator
(`runner/run_v5.py`).

Design highlights:
1. Protocol Symmetry Gate (`verify_symmetry`):
   - Strictly verifies `prompts/prompts_v5.json` (`v2.2`, `schema_version: 5`) before every run/dry-run:
     exact 64 lines across EN/ZH pairs, identical blank-line skeleton, byte-identical system prompt
     reuse across base and `_MM` variants, symmetric bilingual clause markers, symmetric `_MM`
     `user_suffix` anchors, exact SHA-256/byte stats integrity, and strict absence of the retired
     v2.1 no-full-source-draft clause.
2. Key Security & Policy Guards:
   - Reads `DEEPSEEK_API_KEY` / `MINIMAX_API_KEY` (`MINIMAX_CN_API_KEY`) strictly from
     standard environment variables (zero local credential-store or registry reads).
   - Never prints, logs, or persists any API key plaintext.
   - Hard-bans `deepseek-v4-pro` (any DeepSeek Pro model) and enforces `max_tokens <= 65536`
     (default `65536`).
3. Dual-Model Reliable SSE Streaming + White-Box Logprobs:
   - `deepseek-flash-high`: OpenAI SSE, `effort="high"`, `max_tokens=65536` (cap 65536),
     `logprobs=True, top_logprobs=5` -> full-trace `t0_p_zh`, `first_lang_t0_p_zh`,
     `mean_entropy_bits`, `chosen_nll`, `decile_entropy` (`d0..d9`), `decile_p_zh` (`d0..d9`).
   - `minimax-m4-high`: Anthropic SSE, `effort="high"`, `max_tokens=65536` (cap 65536),
     dual `cache_control` (system + last user block).
4. Deterministic Grader Integration & Complete Telemetry:
   - Lazily imports `benchmarks/v5/grader_v5.py::grade_response(task_id, response_text)`.
   - Reuses `metrics_v3.py` cleaning & drift logic for `cot_zh_raw`, `cot_zh_clean`,
     `dominant_cot_lang`, `early_drift_pos`, `answer_zh_clean`, `cot_code_share`, `cot_draft_rewrites`.
5. EN-Only Pilot Calibration (`--pilot-en`), Zero-Survivorship Resume, Offline Regrade (`--regrade`),
   Dry-Run (`--dry-run`), and Comprehensive Offline Self-Test (`--self-test`).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import importlib.util
import json
import os
import random
import re
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

# ---------------------------------------------------------------------------
# Paths & v3 Utility Reuse (Read-Only Import)
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROMPTS_PATH = PROJECT_ROOT / "prompts" / "prompts_v5.json"
DEFAULT_TASKS_PATH = PROJECT_ROOT / "benchmarks" / "v5" / "tasks_v5_formal.json"
DEFAULT_FORMAL_TASKS_PATH = PROJECT_ROOT / "benchmarks" / "v5" / "tasks_v5_formal.json"
DEFAULT_GRADER_PATH = PROJECT_ROOT / "benchmarks" / "v5" / "grader_v5.py"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "v5"
DEFAULT_PILOT_EN_OUTPUT = DEFAULT_DATA_DIR / "pilot_en_runs.jsonl"
DEFAULT_FORMAL_OUTPUT = DEFAULT_DATA_DIR / "formal_runs.jsonl"

RUNNER_DIR = str(Path(__file__).resolve().parent)
if RUNNER_DIR not in sys.path:
    sys.path.insert(0, RUNNER_DIR)

from run_bench_v3 import (  # noqa: E402
    extract_anthropic_parts,
    extract_head_logprobs,
    http_post_anthropic_sse,
    http_post_json,
    http_post_openai_sse,
    summarize_deepseek_logprobs,
)
import metrics_v3  # noqa: E402

# ---------------------------------------------------------------------------
# Policy Constants & Model Profiles
# ---------------------------------------------------------------------------

DEFAULT_MAX_TOKENS = 65536
MAX_ALLOWED_TOKENS_CAP = 65536
TRACK_ORDER = ("math", "code", "audit")
PILOT_PASS_RATE_LOW = 0.30
PILOT_PASS_RATE_HIGH = 0.65

MODEL_PROFILES: dict[str, dict[str, Any]] = {
    "deepseek-flash-high": {
        "provider": "deepseek",
        "protocol": "openai",
        "endpoint": "https://api.deepseek.com/v1/chat/completions",
        "model": "deepseek-flash",
        "effort": "high",
        "max_tokens": DEFAULT_MAX_TOKENS,
        "dual_cache_control": False,
        "capture_logprobs": True,
        "default_conditions": ["V5_EN_Protocol", "V5_ZH_Protocol"],
        "pilot_en_condition": "V5_EN_Protocol",
        "default_workers": 4,
    },
    "minimax-m4-high": {
        "provider": "minimax-cn",
        "protocol": "anthropic",
        "endpoint": "https://api.minimax.cn/anthropic/v1/messages",
        "model": "MiniMax-M4",
        "effort": "high",
        "max_tokens": DEFAULT_MAX_TOKENS,
        "dual_cache_control": True,
        "capture_logprobs": False,
        "default_conditions": ["V5_EN_Protocol_MM", "V5_ZH_Protocol_MM"],
        "pilot_en_condition": "V5_EN_Protocol_MM",
        "default_workers": 4,
    },
}

# Fallback mock tasks ONLY for --dry-run / --self-test when benchmarks/tasks_v5_pilot.json is not yet assembled
MOCK_V5_TASKS: list[dict[str, Any]] = [
    {
        "id": f"v5_{trk}_{idx:02d}",
        "track": trk,
        "subtype": "mock_frontier",
        "difficulty": "frontier",
        "title": f"[MOCK] {trk} #{idx:02d}",
        "prompt": f"[MOCK] CoT-Lang-Bench v5 {trk} pilot task #{idx:02d}.",
        "expected_format": (
            "multifile_patch" if (trk == "code" and idx == 3)
            else ("python" if trk == "code" else "json")
        ),
    }
    for trk in TRACK_ORDER
    for idx in range(1, 4)
]

MOCK_V5_FORMAL_TASKS: list[dict[str, Any]] = [
    {
        "id": f"v5_{trk}_{idx:02d}",
        "track": trk,
        "subtype": "mock_formal_frontier",
        "density_group": (
            "symbol_dense"
            if (trk == "math" or (trk == "code" and idx <= 7))
            else "cjk_dense"
        ),
        "difficulty": "frontier",
        "title": f"[MOCK-FORMAL] {trk} #{idx:02d}",
        "prompt": f"[MOCK-FORMAL] CoT-Lang-Bench v5 {trk} formal task #{idx:02d}.",
        "expected_format": (
            "multifile_patch" if (trk == "code" and idx >= 8)
            else ("python" if trk == "code" else "json")
        ),
    }
    for trk in TRACK_ORDER
    for idx in range(4, 12)
]

FENCED_CODE_BODY_RE = re.compile(r"```[A-Za-z0-9_+\-]*[ \t]*\r?\n([\s\S]*?)```", re.MULTILINE)
FENCED_CODE_OPEN_RE = re.compile(r"^[ \t]*```[^\n]*$", re.MULTILINE)
PY_INDENTED_COMMENT_RE = re.compile(r"^[ \t]+#[^\n]*", re.MULTILINE)
PY_COL0_COMMENT_RE = re.compile(r"^#(?!#|\d)[^\n]*", re.MULTILINE)
PY_INLINE_COMMENT_RE = re.compile(r"(?<=\S)[ \t]+#(?!#|\d)[^\n]*", re.MULTILINE)
PY_DEF_CLASS_RE = re.compile(r"^\s*(?:class\s+([A-Za-z_][A-Za-z0-9_]*)\b|def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\()", re.MULTILINE)

# ---------------------------------------------------------------------------
# 1. Key Loaders & Hard Policy Guards (Zero Plaintext Exposure)
# ---------------------------------------------------------------------------


def load_deepseek_key() -> str:
    """Load DEEPSEEK_API_KEY strictly from environment variables. Never log or print the key."""
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def load_minimax_key() -> str:
    """Load MINIMAX_API_KEY / MINIMAX_CN_API_KEY strictly from environment variables. Never log or print."""
    for env_name in ("MINIMAX_API_KEY", "MINIMAX_CN_API_KEY"):
        env_key = os.environ.get(env_name, "").strip()
        if env_key:
            return env_key
    return ""


def enforce_policy_guards(profile: dict[str, Any]) -> None:
    model_name = str(profile.get("model") or "").lower()
    provider = str(profile.get("provider") or "").lower()
    if (provider == "deepseek" or "deepseek" in model_name) and "pro" in model_name:
        raise ValueError(f"Policy violation: DeepSeek Pro models are strictly forbidden ({profile.get('model')})")
    max_tok = int(profile.get("max_tokens") or 0)
    if max_tok <= 0 or max_tok > MAX_ALLOWED_TOKENS_CAP:
        raise ValueError(
            f"Policy violation: max_tokens={max_tok} out of allowed range [1, {MAX_ALLOWED_TOKENS_CAP}]"
        )


# ---------------------------------------------------------------------------
# 2. Prompt Suite Loading & Symmetry Verification (`verify_symmetry`)
# ---------------------------------------------------------------------------


def verify_symmetry(prompts_data: dict[str, Any]) -> dict[str, Any]:
    """
    Validate strict single-factor symmetry across all 4 v5 (v2.2) conditions:
      - `schema_version == 5` and `protocol_version == "v2.2"`
      - Exact 64 lines in EN & ZH system prompts
      - Identical blank-line skeleton indices
      - Byte-identical system_prompt between base and `_MM` variants
      - Bilingual symmetric markers for all remaining clauses at exact 1-based lines
      - Symmetric Turn-0 `user_suffix` markers on `_MM` variants and empty suffix on base variants
      - Strict absence of retired v2.1 no-full-source-draft markers
      - Exact `stats` (system_lines, system_chars, system_utf8_bytes, system_sha256, user_suffix_*)
    Raises AssertionError if any symmetry invariant is violated.
    """
    assert prompts_data.get("schema_version") == 5, f"Expected schema_version=5, got {prompts_data.get('schema_version')!r}"
    assert prompts_data.get("protocol_version") == "v2.2", f"Expected protocol_version='v2.2', got {prompts_data.get('protocol_version')!r}"

    conds = prompts_data.get("conditions") or {}
    required_conds = ("V5_EN_Protocol", "V5_ZH_Protocol", "V5_EN_Protocol_MM", "V5_ZH_Protocol_MM")
    for cname in required_conds:
        assert cname in conds, f"Missing required condition: {cname}"

    spec = prompts_data.get("symmetry_spec") or {}
    expected_lines = int(spec.get("expected_system_lines") or 64)
    assert expected_lines == 64, f"v2.2 expected_system_lines must be 64, got {expected_lines}"

    en_sys = conds["V5_EN_Protocol"]["system_prompt"]
    zh_sys = conds["V5_ZH_Protocol"]["system_prompt"]
    en_mm_sys = conds["V5_EN_Protocol_MM"]["system_prompt"]
    zh_mm_sys = conds["V5_ZH_Protocol_MM"]["system_prompt"]

    assert en_sys == en_mm_sys, "V5_EN_Protocol and V5_EN_Protocol_MM must share byte-identical system_prompt"
    assert zh_sys == zh_mm_sys, "V5_ZH_Protocol and V5_ZH_Protocol_MM must share byte-identical system_prompt"

    en_lines = en_sys.split("\n")
    zh_lines = zh_sys.split("\n")
    assert len(en_lines) == expected_lines, f"V5_EN_Protocol line count {len(en_lines)} != {expected_lines}"
    assert len(zh_lines) == expected_lines, f"V5_ZH_Protocol line count {len(zh_lines)} != {expected_lines}"
    assert len(en_lines) == len(zh_lines), f"EN/ZH line count mismatch: {len(en_lines)} vs {len(zh_lines)}"

    en_blanks = [i + 1 for i, ln in enumerate(en_lines) if not ln.strip()]
    zh_blanks = [i + 1 for i, ln in enumerate(zh_lines) if not ln.strip()]
    assert en_blanks == zh_blanks, f"Blank-line structural mismatch: EN={en_blanks} vs ZH={zh_blanks}"
    if spec.get("blank_line_indices_1based") is not None:
        assert en_blanks == spec["blank_line_indices_1based"], "Blank-line skeleton differs from symmetry_spec"

    # Verify every bilingual clause marker at its exact 1-based line position
    checked_clauses = []
    for chk in spec.get("symmetric_clause_checks") or []:
        cid = chk["clause_id"]
        line_no = int(chk["line_1based"])
        en_line = en_lines[line_no - 1]
        zh_line = zh_lines[line_no - 1]
        for mk in chk.get("en_markers") or []:
            assert mk in en_line, f"Symmetry check '{cid}' (line {line_no}) missing EN marker: {mk!r}"
        for mk in chk.get("zh_markers") or []:
            assert mk in zh_line, f"Symmetry check '{cid}' (line {line_no}) missing ZH marker: {mk!r}"
        checked_clauses.append({"clause_id": cid, "line_1based": line_no, "ok": True})

    # Verify suffix pairing
    assert (conds["V5_EN_Protocol"].get("user_suffix") or "") == "", "V5_EN_Protocol must have empty user_suffix"
    assert (conds["V5_ZH_Protocol"].get("user_suffix") or "") == "", "V5_ZH_Protocol must have empty user_suffix"
    en_suf = conds["V5_EN_Protocol_MM"].get("user_suffix") or ""
    zh_suf = conds["V5_ZH_Protocol_MM"].get("user_suffix") or ""
    assert en_suf.strip() and zh_suf.strip(), "Both _MM variants must have non-empty user_suffix"

    mm_chk = spec.get("mm_suffix_clause_checks") or {}
    for mk in mm_chk.get("en_markers") or []:
        assert mk in en_suf, f"V5_EN_Protocol_MM user_suffix missing EN marker: {mk!r}"
    for mk in mm_chk.get("zh_markers") or []:
        assert mk in zh_suf, f"V5_ZH_Protocol_MM user_suffix missing ZH marker: {mk!r}"

    # Verify retired v2.1 no-full-source-draft markers are strictly absent
    forb = spec.get("forbidden_markers") or {
        "en": ["No Full-Source Draft Rewriting", "full source-code drafts"],
        "zh": ["禁完整源码默写", "反复默写完整源码草稿"],
    }
    for mk in forb.get("en") or []:
        assert mk not in en_sys, f"Retired v2.1 EN marker still in system_prompt: {mk!r}"
        assert mk not in en_suf, f"Retired v2.1 EN marker still in user_suffix: {mk!r}"
    for mk in forb.get("zh") or []:
        assert mk not in zh_sys, f"Retired v2.1 ZH marker still in system_prompt: {mk!r}"
        assert mk not in zh_suf, f"Retired v2.1 ZH marker still in user_suffix: {mk!r}"

    # Verify cot_target / output_lang_target / stats integrity
    assert conds["V5_EN_Protocol"]["cot_target"] == "en" and conds["V5_EN_Protocol_MM"]["cot_target"] == "en"
    assert conds["V5_ZH_Protocol"]["cot_target"] == "zh" and conds["V5_ZH_Protocol_MM"]["cot_target"] == "zh"
    for cname in required_conds:
        cobj = conds[cname]
        assert cobj.get("output_lang_target") == "zh", f"{cname} must lock output_lang_target='zh'"
        st = cobj.get("stats") or {}
        sp_b = cobj["system_prompt"].encode("utf-8")
        sf_s = cobj.get("user_suffix") or ""
        sf_b = sf_s.encode("utf-8")
        assert st.get("system_lines") == len(cobj["system_prompt"].split("\n")), f"{cname} stats.system_lines mismatch"
        assert st.get("system_chars") == len(cobj["system_prompt"]), f"{cname} stats.system_chars mismatch"
        assert st.get("system_utf8_bytes") == len(sp_b), f"{cname} stats.system_utf8_bytes mismatch"
        assert st.get("system_sha256") == hashlib.sha256(sp_b).hexdigest(), f"{cname} stats.system_sha256 mismatch"
        assert st.get("user_suffix_chars") == len(sf_s), f"{cname} stats.user_suffix_chars mismatch"
        assert st.get("user_suffix_utf8_bytes") == len(sf_b), f"{cname} stats.user_suffix_utf8_bytes mismatch"
        exp_sf_sha = hashlib.sha256(sf_b).hexdigest() if sf_s else None
        assert st.get("user_suffix_sha256") == exp_sf_sha, f"{cname} stats.user_suffix_sha256 mismatch"

    return {
        "ok": True,
        "protocol_version": prompts_data.get("protocol_version"),
        "system_lines_en": len(en_lines),
        "system_lines_zh": len(zh_lines),
        "blank_lines_count": len(en_blanks),
        "clauses_verified": len(checked_clauses),
        "mm_suffix_verified": True,
        "v21_clause_removed": True,
    }


def load_prompts_v5(path: Path | str = DEFAULT_PROMPTS_PATH) -> tuple[dict[str, Any], dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    sym = verify_symmetry(data)
    return data["conditions"], sym


# ---------------------------------------------------------------------------
# 3. Tasks Loading & Dynamic Grader Integration
# ---------------------------------------------------------------------------


def load_tasks_v5(
    path: Path | str = DEFAULT_TASKS_PATH,
    allow_mock_if_missing: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    p = Path(path)
    if not p.exists():
        if allow_mock_if_missing:
            mock_pool = MOCK_V5_FORMAL_TASKS if "formal" in p.name.lower() else MOCK_V5_TASKS
            print(f"[dry-run] {p} not found yet; using mock v5 task list ({len(mock_pool)} tasks)", flush=True)
            return [dict(t) for t in mock_pool], True
        raise FileNotFoundError(f"Tasks file not found: {p}")
    with open(p, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return data, False
    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        return data["tasks"], False
    raise ValueError(f"Unsupported tasks schema in {p}")


def load_grader_fn(grader_path: Path | str = DEFAULT_GRADER_PATH) -> Callable[[str, str], dict[str, Any]] | None:
    """Dynamically and lazily load `grade_response(task_id, response_text)` from benchmarks/grader_v5.py."""
    p = Path(grader_path)
    if not p.exists():
        return None
    mod_name = f"cot_v5_grader_{abs(hash(str(p.resolve())))}"
    spec = importlib.util.spec_from_file_location(mod_name, str(p))
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to build module spec for {p}")
    module = importlib.util.module_from_spec(spec)
    bdir = str(p.parent.resolve())
    if bdir not in sys.path:
        sys.path.insert(0, bdir)
    spec.loader.exec_module(module)
    fn = getattr(module, "grade_response", None)
    if not callable(fn):
        raise AttributeError(f"{p} does not expose callable `grade_response(task_id, response_text)`")
    return fn


# ---------------------------------------------------------------------------
# 4. CoT & Answer Telemetry (Reusing metrics_v3.py Cleaning & Drift Logic)
# ---------------------------------------------------------------------------


def build_task_nlp_context(tasks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Build per-task identifier whitelists & prompt n-grams matching metrics_v3.build_task_maps."""
    prose_keep = {
        "the", "and", "for", "not", "with", "this", "that", "from", "have", "are", "was",
        "were", "will", "would", "should", "could", "can", "may", "all", "any", "only",
        "when", "then", "else", "more", "most", "some", "each", "both", "into", "after",
        "before", "about", "because", "while", "where", "first", "second", "third", "check",
        "need", "must", "still", "already", "never", "always", "same", "other", "another",
        "here", "there", "they", "them", "their", "our", "your", "his", "her", "its",
        "but", "yet", "also", "just", "very", "too", "how", "why", "what", "which", "who",
    }
    ctx: dict[str, dict[str, Any]] = {}
    for t in tasks:
        tid = t["id"]
        prompt = t.get("prompt") or ""
        tokens: set[str] = set()
        for blk in metrics_v3.FENCED_CODE_RE.findall(prompt) + metrics_v3.INLINE_CODE_RE.findall(prompt):
            for tok in metrics_v3.IDENT_TOKEN_RE.findall(blk):
                low = tok.lower()
                if len(low) >= 2:
                    tokens.add(low)
                    for part in low.split("_"):
                        if len(part) >= 2:
                            tokens.add(part)
        for tok in metrics_v3.CODE_IDENT_RE.findall(prompt):
            low = tok.lower()
            if len(low) >= 2:
                tokens.add(low)
        pn = metrics_v3.normalize_for_overlap(prompt)
        ctx[tid] = {
            "whitelist": tokens - prose_keep,
            "prompt_norm": pn,
            "prompt_ngrams": metrics_v3.extract_ngrams(pn, 4),
        }
    return ctx


def compute_cot_code_metrics(thinking: str) -> tuple[float, int]:
    """Compute fenced code share and draft rewrite counter in thinking trace."""
    txt = thinking or ""
    if not txt:
        return 0.0, 0
    bodies = FENCED_CODE_BODY_RE.findall(txt)
    code_chars = sum(len(b) for b in bodies)
    code_share = round(min(1.0, code_chars / max(1, len(txt))), 4)

    sym_counts: Counter[str] = Counter()
    for m in PY_DEF_CLASS_RE.finditer(txt):
        cname, fname = m.group(1), m.group(2)
        if cname:
            sym_counts[f"class:{cname}"] += 1
        elif fname and fname not in ("__init__", "__repr__", "__str__"):
            sym_counts[f"def:{fname}"] += 1
    max_sym_repeat = max(sym_counts.values()) if sym_counts else 0
    substantial_blocks = sum(1 for b in bodies if len(b.strip()) >= 120)
    draft_rewrites = int(max(max_sym_repeat, substantial_blocks))
    return code_share, draft_rewrites


def _mask_preserving_newlines(match: re.Match[str]) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in match.group(0))


def strip_code_and_py_comments_preserve_offsets(text: str) -> str:
    """
    Strip fenced code blocks (closed or unclosed trailing) and Python `#` comments
    while preserving exact string length and newline layout so character offsets
    (`first_drift_char_pos`, `early_drift_pos`) remain exact in the original trace.

    Preserves Markdown `##`/`###` headings, `#1` numeric refs, `C#`, and URL `#anchors`.
    """
    if not text:
        return ""
    s = metrics_v3.FENCED_CODE_RE.sub(_mask_preserving_newlines, text)
    # Handle an unclosed trailing code fence (e.g., from 64K truncation mid-block)
    unclosed = FENCED_CODE_OPEN_RE.search(s)
    if unclosed is not None:
        tail = s[unclosed.start():]
        s = s[:unclosed.start()] + "".join("\n" if ch == "\n" else " " for ch in tail)
    s = PY_INDENTED_COMMENT_RE.sub(_mask_preserving_newlines, s)
    s = PY_COL0_COMMENT_RE.sub(_mask_preserving_newlines, s)
    s = PY_INLINE_COMMENT_RE.sub(_mask_preserving_newlines, s)
    return s


def compute_text_telemetry(
    thinking: str,
    final_answer: str,
    cot_target: str | None = None,
    task_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute all CoT & final-answer language/drift/code-draft telemetry fields using metrics_v3."""
    t_txt = thinking or ""
    a_txt = final_answer or ""
    tctx = task_ctx or {}
    extra_sw = tctx.get("whitelist") or set()
    p_norm = tctx.get("prompt_norm") or ""
    p_ng = tctx.get("prompt_ngrams") or set()

    # Keep cot_zh_raw strictly on unmodified thinking text
    raw_u = metrics_v3.count_lang_units(t_txt, strip_code=False)
    # Strip fenced code blocks and Python `#` comments before clean ratio & drift analysis
    t_prose = strip_code_and_py_comments_preserve_offsets(t_txt)
    clean_u = metrics_v3.count_lang_units(t_prose, strip_code=True, extra_stopwords=extra_sw)
    ans_clean_u = metrics_v3.count_lang_units(a_txt, strip_code=True, extra_stopwords=extra_sw)

    cot_zh_raw = raw_u["zh_char_ratio"]
    cot_zh_clean = clean_u["zh_char_ratio"] if clean_u["zh_char_ratio"] is not None else cot_zh_raw
    dominant_cot_lang = metrics_v3.classify_ratio(cot_zh_clean)
    answer_zh_clean = ans_clean_u["zh_char_ratio"]

    ans_norm = metrics_v3.normalize_for_overlap(a_txt)
    ans_ng = metrics_v3.extract_ngrams(ans_norm, 4)
    drift = metrics_v3.analyze_segments_and_drift(
        t_prose,
        extra_stopwords=extra_sw,
        prompt_norm=p_norm,
        prompt_ngrams=p_ng,
        ans_norm=ans_norm,
        ans_ngrams=ans_ng,
    )

    init_lang = drift.get("initial_cot_lang", "none")
    early_drift_pos = drift.get("first_drift_ratio")
    if cot_target in ("zh", "en") and init_lang in ("zh", "en") and init_lang != cot_target:
        early_drift_pos = 0.0
    elif cot_target == "zh" and not drift.get("zh_to_en_drift"):
        early_drift_pos = None
    elif cot_target == "en" and not drift.get("en_to_zh_drift"):
        early_drift_pos = None

    cot_code_share, cot_draft_rewrites = compute_cot_code_metrics(t_txt)

    return {
        "cot_zh_raw": cot_zh_raw,
        "cot_zh_clean": cot_zh_clean,
        "dominant_cot_lang": dominant_cot_lang,
        "early_drift_pos": early_drift_pos,
        "initial_cot_lang": init_lang,
        "any_drift": bool(drift.get("any_drift")) or (early_drift_pos == 0.0),
        "zh_to_en_drift": bool(drift.get("zh_to_en_drift")) or (cot_target == "zh" and init_lang == "en"),
        "en_to_zh_drift": bool(drift.get("en_to_zh_drift")) or (cot_target == "en" and init_lang == "zh"),
        "first_drift_char_pos": 0 if (early_drift_pos == 0.0) else drift.get("first_drift_char_pos"),
        "answer_zh_clean": answer_zh_clean,
        "cot_code_share": cot_code_share,
        "cot_draft_rewrites": cot_draft_rewrites,
        "thinking_chars": len(t_txt),
        "thinking_utf8_bytes": len(t_txt.encode("utf-8")),
        "answer_chars": len(a_txt),
        "answer_utf8_bytes": len(a_txt.encode("utf-8")),
    }


def flatten_whitebox_logprobs(lp_summary: dict[str, Any] | None) -> dict[str, Any]:
    """Extract required top-level DeepSeek white-box fields from summarize_deepseek_logprobs()."""
    if not isinstance(lp_summary, dict):
        return {
            "t0_p_zh": None,
            "first_lang_t0_p_zh": None,
            "mean_entropy_bits": None,
            "chosen_nll": None,
            "decile_entropy": None,
            "decile_p_zh": None,
        }
    ov = lp_summary.get("reasoning_overall") or {}
    decs = lp_summary.get("reasoning_deciles") or []
    dec_ent: dict[str, float | None] = {}
    dec_pzh: dict[str, float | None] = {}
    for d in decs:
        if isinstance(d, dict) and d.get("decile") is not None:
            dk = f"d{int(d['decile'])}"
            dec_ent[dk] = d.get("mean_entropy_top5_bits")
            dec_pzh[dk] = d.get("mean_p_zh_top5")
    return {
        "t0_p_zh": lp_summary.get("t0_p_zh_top5"),
        "first_lang_t0_p_zh": lp_summary.get("first_lang_tok_p_zh_top5"),
        "mean_entropy_bits": ov.get("mean_entropy_top5_bits"),
        "chosen_nll": ov.get("mean_chosen_nll"),
        "decile_entropy": dec_ent if dec_ent else None,
        "decile_p_zh": dec_pzh if dec_pzh else None,
    }


def apply_grading(
    rec: dict[str, Any],
    grade_fn: Callable[[str, str], dict[str, Any]] | None,
) -> dict[str, Any]:
    """Attach deterministic grader fields cleanly; never crash runner on malformed output."""
    if not rec.get("ok"):
        rec.update({
            "score": None,
            "passed": None,
            "pass1_score": None,
            "pass2_score": None,
            "passed_cases": None,
            "total_cases": None,
            "grade_error": "api_failed",
            "grade_details": [],
        })
        return rec

    if grade_fn is None:
        rec.update({
            "score": None,
            "passed": None,
            "pass1_score": None,
            "pass2_score": None,
            "passed_cases": None,
            "total_cases": None,
            "grade_error": "grader_not_available",
            "grade_details": [],
        })
        return rec

    ans = rec.get("final_answer") or ""
    if rec.get("is_empty_answer") or not ans.strip():
        rec.update({
            "score": 0.0,
            "passed": False,
            "pass1_score": 0.0,
            "pass2_score": 0.0,
            "passed_cases": 0,
            "total_cases": 0,
            "grade_error": "empty_answer",
            "grade_details": [],
        })
        return rec

    try:
        g = grade_fn(rec["task_id"], ans)
        sc = float(g.get("score", 0.0))
        rec.update({
            "score": round(sc, 4),
            "passed": bool(g.get("passed", sc >= 9.99)),
            "pass1_score": round(float(g.get("pass1_score", 0.0)), 4) if g.get("pass1_score") is not None else None,
            "pass2_score": round(float(g.get("pass2_score", 0.0)), 4) if g.get("pass2_score") is not None else None,
            "passed_cases": int(g.get("passed_cases", 0)) if g.get("passed_cases") is not None else None,
            "total_cases": int(g.get("total_cases", 0)) if g.get("total_cases") is not None else None,
            "grade_error": g.get("error"),
            "grade_details": g.get("details") or [],
        })
    except Exception as exc:
        rec.update({
            "score": 0.0,
            "passed": False,
            "pass1_score": 0.0,
            "pass2_score": 0.0,
            "passed_cases": 0,
            "total_cases": 0,
            "grade_error": f"grader_exception: {type(exc).__name__}: {exc}",
            "grade_details": [],
        })
    return rec


# ---------------------------------------------------------------------------
# 5. Zero-Survivorship Resume & Payload Builders
# ---------------------------------------------------------------------------


def load_completed_keys(output_path: Path | str) -> set[tuple[str, str, str, int]]:
    """
    Zero-Survivorship Bias Resume:
      - Any `ok=True` record (INCLUDING `is_truncated=True`, `is_empty_answer=True`, `score=0.0`)
        OR any `terminal=True` record is permanently locked and NEVER resampled.
      - Transient transport failures (`ok=False` and `terminal=False`) may be retried on resume.
    """
    done: set[tuple[str, str, str, int]] = set()
    p = Path(output_path)
    if not p.exists():
        return done
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("ok") or rec.get("terminal"):
                done.add((
                    str(rec.get("model_key") or ""),
                    str(rec.get("task_id") or ""),
                    str(rec.get("condition") or ""),
                    int(rec.get("rep") or 0),
                ))
    return done


def build_openai_payload(job: dict[str, Any], profile: dict[str, Any], stream: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": profile["model"],
        "max_tokens": int(profile["max_tokens"]),
        "messages": [
            {"role": "system", "content": job["system_prompt"]},
            {"role": "user", "content": job["user_prompt"]},
        ],
    }
    if profile.get("effort"):
        payload["reasoning_effort"] = profile["effort"]
    if profile.get("capture_logprobs"):
        payload["logprobs"] = True
        payload["top_logprobs"] = 5
    if stream:
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
    return payload


def build_anthropic_payload(job: dict[str, Any], profile: dict[str, Any], stream: bool) -> dict[str, Any]:
    sys_block: dict[str, Any] = {
        "type": "text",
        "text": job["system_prompt"],
        "cache_control": {"type": "ephemeral"},
    }
    user_block: dict[str, Any] = {"type": "text", "text": job["user_prompt"]}
    if profile.get("dual_cache_control", True):
        user_block["cache_control"] = {"type": "ephemeral"}

    payload: dict[str, Any] = {
        "model": profile["model"],
        "max_tokens": int(profile["max_tokens"]),
        "system": [sys_block],
        "thinking": {"type": "adaptive"},
        "messages": [{"role": "user", "content": [user_block]}],
    }
    if profile.get("effort"):
        payload["output_config"] = {"effort": profile["effort"]}
    if stream:
        payload["stream"] = True
    return payload


def parse_provider_body(
    job: dict[str, Any],
    profile: dict[str, Any],
    body: dict[str, Any],
    elapsed: float,
    attempts: int,
    use_stream: bool,
    task_ctx: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Normalize OpenAI (DeepSeek) or Anthropic (MiniMax) response body into canonical v5 record."""
    protocol = profile["protocol"]
    run_id = f"{job['model_key']}__{job['task_id']}__{job['condition']}__r{job['rep']}"
    ts_now = datetime.now(timezone.utc).isoformat()

    if protocol == "anthropic":
        base_resp = body.get("base_resp") or {}
        if base_resp.get("status_code", 0) not in (0, None):
            return None, f"base_resp error: {base_resp}"
        thinking_text, final_answer, other_blocks = extract_anthropic_parts(body)
        finish_reason = body.get("stop_reason")
        is_truncated = (finish_reason == "max_tokens")
        if (not is_truncated) and not final_answer.strip() and not thinking_text.strip() and not other_blocks:
            return None, "Empty thinking, final_answer, and blocks returned"
        usage = body.get("usage") or {}
        out_details = usage.get("output_tokens_details") or {}
        thinking_tokens = out_details.get("thinking_tokens")
        output_tokens = usage.get("output_tokens")
        in_uncached = int(usage.get("input_tokens") or 0)
        cache_read = int(usage.get("cache_read_input_tokens") or 0)
        cache_create = int(usage.get("cache_creation_input_tokens") or 0)
        input_tokens = in_uncached + cache_read + cache_create
        cache_hit_ratio = round(cache_read / input_tokens, 4) if input_tokens > 0 else 0.0
        wb = flatten_whitebox_logprobs(None)
        head_lp = None
        resp_model = body.get("model") or profile["model"]
    else:
        choices = body.get("choices") or []
        if not choices:
            return None, "Empty choices in OpenAI response"
        c0 = choices[0]
        msg = c0.get("message") or {}
        thinking_text = msg.get("reasoning_content") or ""
        final_answer = msg.get("content") or ""
        finish_reason = c0.get("finish_reason")
        is_truncated = (finish_reason == "length")
        if (not is_truncated) and not final_answer.strip() and not thinking_text.strip():
            return None, "Empty reasoning_content and content returned"
        usage = body.get("usage") or {}
        pt_details = usage.get("prompt_tokens_details") or {}
        ct_details = usage.get("completion_tokens_details") or {}
        input_tokens = int(usage.get("prompt_tokens") or 0)
        cache_read_raw = usage.get("prompt_cache_hit_tokens")
        if cache_read_raw is None:
            cache_read_raw = pt_details.get("cached_tokens") or 0
        cache_read = int(cache_read_raw or 0)
        cache_hit_ratio = round(cache_read / input_tokens, 4) if input_tokens > 0 else 0.0
        output_tokens = usage.get("completion_tokens")
        thinking_tokens = ct_details.get("reasoning_tokens")

        lp_obj = c0.get("logprobs") if isinstance(c0.get("logprobs"), dict) else {}
        rc_lps = lp_obj.get("reasoning_content") or []
        ct_lps = lp_obj.get("content") or []
        lp_summary = summarize_deepseek_logprobs(rc_lps, ct_lps) if (rc_lps or ct_lps) else None
        wb = flatten_whitebox_logprobs(lp_summary)
        head_lp = extract_head_logprobs(rc_lps, 5)
        resp_model = body.get("model") or profile["model"]

    is_empty_answer = not bool((final_answer or "").strip())
    txt_tel = compute_text_telemetry(
        thinking_text,
        final_answer,
        cot_target=job.get("cot_target"),
        task_ctx=task_ctx,
    )

    rec: dict[str, Any] = {
        "schema_version": 5,
        "run_id": run_id,
        "task_id": job["task_id"],
        "track": job["track"],
        "density_group": job.get("density_group"),
        "model_key": job["model_key"],
        "model": resp_model,
        "provider": profile["provider"],
        "protocol": f"{protocol}{'-sse' if use_stream else ''}",
        "effort": profile.get("effort"),
        "max_tokens": int(profile["max_tokens"]),
        "condition": job["condition"],
        "cot_target": job.get("cot_target"),
        "rep": int(job["rep"]),
        "timestamp": ts_now,
        "attempts": attempts,
        "ok": True,
        "terminal": True,
        "error": None,
        "finish_reason": finish_reason,
        "is_truncated": bool(is_truncated),
        "is_empty_answer": bool(is_empty_answer),
        # Grading placeholders (filled immediately by apply_grading)
        "score": None,
        "passed": None,
        "pass1_score": None,
        "pass2_score": None,
        "passed_cases": None,
        "total_cases": None,
        "grade_error": None,
        "grade_details": [],
        # Usage & timing
        "input_tokens": input_tokens,
        "thinking_tokens": thinking_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_hit_ratio": cache_hit_ratio,
        "elapsed_s": elapsed,
        # Text & language telemetry
        **txt_tel,
        # DeepSeek white-box logprobs telemetry
        **wb,
        "first_reasoning_logprobs": head_lp,
        # Full trace payload
        "thinking": thinking_text,
        "final_answer": final_answer,
    }
    return rec, None


def make_failed_record(
    job: dict[str, Any],
    profile: dict[str, Any],
    use_stream: bool,
    attempts: int,
    last_status: int | None,
    last_err: str | None,
    is_timeout_err: bool,
) -> dict[str, Any]:
    run_id = f"{job['model_key']}__{job['task_id']}__{job['condition']}__r{job['rep']}"
    return {
        "schema_version": 5,
        "run_id": run_id,
        "task_id": job["task_id"],
        "track": job["track"],
        "density_group": job.get("density_group"),
        "model_key": job["model_key"],
        "model": profile["model"],
        "provider": profile["provider"],
        "protocol": f"{profile['protocol']}{'-sse' if use_stream else ''}",
        "effort": profile.get("effort"),
        "max_tokens": int(profile["max_tokens"]),
        "condition": job["condition"],
        "cot_target": job.get("cot_target"),
        "rep": int(job["rep"]),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "attempts": attempts,
        "ok": False,
        "terminal": bool(is_timeout_err),
        "error": f"status={last_status} err={last_err}",
        "finish_reason": "timeout_terminal" if is_timeout_err else None,
        "is_truncated": bool(is_timeout_err),
        "is_empty_answer": True,
        "score": 0.0 if is_timeout_err else None,
        "passed": False if is_timeout_err else None,
        "pass1_score": 0.0 if is_timeout_err else None,
        "pass2_score": 0.0 if is_timeout_err else None,
        "passed_cases": 0 if is_timeout_err else None,
        "total_cases": 0 if is_timeout_err else None,
        "grade_error": "timeout_terminal" if is_timeout_err else "api_failed",
        "grade_details": [],
        "input_tokens": 0,
        "thinking_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": 0,
        "cache_hit_ratio": 0.0,
        "elapsed_s": None,
        "cot_zh_raw": None,
        "cot_zh_clean": None,
        "dominant_cot_lang": "none",
        "early_drift_pos": None,
        "initial_cot_lang": "none",
        "any_drift": False,
        "zh_to_en_drift": False,
        "en_to_zh_drift": False,
        "first_drift_char_pos": None,
        "answer_zh_clean": None,
        "cot_code_share": 0.0,
        "cot_draft_rewrites": 0,
        "thinking_chars": 0,
        "thinking_utf8_bytes": 0,
        "answer_chars": 0,
        "answer_utf8_bytes": 0,
        "t0_p_zh": None,
        "first_lang_t0_p_zh": None,
        "mean_entropy_bits": None,
        "chosen_nll": None,
        "decile_entropy": None,
        "decile_p_zh": None,
        "first_reasoning_logprobs": None,
        "thinking": "",
        "final_answer": "",
    }


def run_one_job(
    job: dict[str, Any],
    api_key: str,
    profile: dict[str, Any],
    cfg: dict[str, Any],
    grade_fn: Callable[[str, str], dict[str, Any]] | None,
    task_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    enforce_policy_guards(profile)
    protocol = profile["protocol"]
    use_stream = bool(cfg["stream"])

    if protocol == "anthropic":
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
        payload = build_anthropic_payload(job, profile, stream=use_stream)
    else:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        payload = build_openai_payload(job, profile, stream=use_stream)

    last_err = None
    last_status = None
    total_attempts = 0
    timeout_retries_used = 0
    is_timeout_err = False

    for attempt in range(1, int(cfg["max_retries"]) + 1):
        total_attempts = attempt
        if use_stream:
            if protocol == "anthropic":
                ok, status, elapsed, body, err = http_post_anthropic_sse(
                    profile["endpoint"],
                    headers,
                    payload,
                    read_timeout=cfg["stream_read_timeout"],
                    max_wall_time=cfg["timeout"],
                )
            else:
                ok, status, elapsed, body, err = http_post_openai_sse(
                    profile["endpoint"],
                    headers,
                    payload,
                    read_timeout=cfg["stream_read_timeout"],
                    max_wall_time=cfg["timeout"],
                )
        else:
            ok, status, elapsed, body, err = http_post_json(
                profile["endpoint"], headers, payload, timeout=cfg["timeout"]
            )

        last_status = status
        is_timeout_err = False
        if ok and isinstance(body, dict):
            rec, parse_err = parse_provider_body(
                job, profile, body, elapsed, total_attempts, use_stream, task_ctx=task_ctx
            )
            if rec is not None:
                return apply_grading(rec, grade_fn)
            last_err = parse_err
        else:
            last_err = err
            err_l = str(last_err).lower()
            is_timeout_err = (
                status in (408, 504)
                or "timed out" in err_l
                or "timeout" in err_l
            )

        if is_timeout_err:
            if timeout_retries_used >= int(cfg["timeout_max_retries"]) or attempt == int(cfg["max_retries"]):
                break
            timeout_retries_used += 1
        else:
            retryable = (
                (status is None)
                or (status in (429, 500, 502, 503))
                or ("Empty" in str(last_err))
                or ("Incomplete" in str(last_err))
            )
            if not retryable or attempt == int(cfg["max_retries"]):
                break
        backoff = min(30.0, (2.0 ** attempt) + random.uniform(0.3, 1.5))
        time.sleep(backoff)

    return make_failed_record(job, profile, use_stream, total_attempts, last_status, last_err, is_timeout_err)


# ---------------------------------------------------------------------------
# 6. Cache-Chaining Provider Lane Scheduler
# ---------------------------------------------------------------------------


def chain_batches_by_system_prompt(batches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: list[list[dict[str, Any]]] = []
    seen: dict[str, int] = {}
    for b in batches:
        sp = b["task_queues"][0][1][0]["system_prompt"]
        if sp in seen:
            groups[seen[sp]].append(b)
        else:
            seen[sp] = len(groups)
            groups.append([b])
    out: list[dict[str, Any]] = []
    for g in groups:
        out.extend(g)
    return out


def is_quota_or_billing_error(err_str: str) -> bool:
    low = (err_str or "").lower()
    return any(
        kw in low
        for kw in (
            "http 402",
            "insufficient",
            "quota",
            "balance",
            "credit",
            "billing",
            "exhausted",
            "usage limit",
            "plan limit",
        )
    )


def run_provider_lane(
    provider_name: str,
    cond_batches: list[dict[str, Any]],
    api_key: str,
    workers: int,
    cfg: dict[str, Any],
    grade_fn: Callable[[str, str], dict[str, Any]] | None,
    task_ctx_map: dict[str, dict[str, Any]],
    record_cb: Callable[[dict[str, Any], str], None],
) -> None:
    """Cache-keepalive event-driven concurrent scheduler with quota circuit breaker."""
    last_sys_text: str | None = None
    last_sys_ts = 0.0
    consec_fail = 0
    halted = False

    def check_halt(rec: dict[str, Any]) -> bool:
        nonlocal consec_fail, halted
        if rec.get("ok"):
            consec_fail = 0
            return False
        err_s = str(rec.get("error") or "")
        consec_fail += 1
        if is_quota_or_billing_error(err_s) or consec_fail >= 4:
            halted = True
            print(
                f"[CIRCUIT_OPEN] Halting provider '{provider_name}' (consec_fail={consec_fail}, err={err_s[:200]})",
                flush=True,
            )
            return True
        return False

    for batch in cond_batches:
        if halted:
            break
        profile = batch["profile"]
        task_queues = batch["task_queues"]
        if not task_queues:
            continue

        batch_workers = max(1, min(int(workers), int(profile.get("default_workers") or workers)))
        sys_text = task_queues[0][1][0]["system_prompt"]
        sys_already_hot = (sys_text == last_sys_text) and ((time.perf_counter() - last_sys_ts) < 180.0)

        hit_q: deque[tuple[dict[str, Any], str]] = deque()
        warm_q: deque[tuple[str, dict[str, Any], list[dict[str, Any]]]] = deque()

        if not sys_already_hot:
            t0_id, t0_jobs = task_queues[0]
            rec0 = run_one_job(t0_jobs[0], api_key, profile, cfg, grade_fn, task_ctx=task_ctx_map.get(t0_id))
            record_cb(rec0, "SYSW")
            if check_halt(rec0):
                break
            last_sys_text = sys_text
            last_sys_ts = time.perf_counter()
            for rj in t0_jobs[1:]:
                hit_q.append((rj, "HIT "))
            for tid, jlist in task_queues[1:]:
                warm_q.append((tid, jlist[0], jlist[1:]))
        else:
            for tid, jlist in task_queues:
                warm_q.append((tid, jlist[0], jlist[1:]))

        if not hit_q and not warm_q:
            continue

        with concurrent.futures.ThreadPoolExecutor(max_workers=batch_workers) as ex:
            in_flight: dict[concurrent.futures.Future, tuple[str, list[dict[str, Any]]]] = {}

            def fill_slots() -> None:
                while len(in_flight) < batch_workers and not halted:
                    if hit_q:
                        job, tag = hit_q.popleft()
                        fut = ex.submit(
                            run_one_job, job, api_key, profile, cfg, grade_fn, task_ctx_map.get(job["task_id"])
                        )
                        in_flight[fut] = (tag, [])
                    elif warm_q:
                        tid, first_j, rest_j = warm_q.popleft()
                        fut = ex.submit(
                            run_one_job, first_j, api_key, profile, cfg, grade_fn, task_ctx_map.get(tid)
                        )
                        in_flight[fut] = ("WARM", rest_j)
                    else:
                        break

            fill_slots()
            while in_flight:
                done_set, _ = concurrent.futures.wait(
                    in_flight.keys(), return_when=concurrent.futures.FIRST_COMPLETED
                )
                for fut in done_set:
                    tag, followups = in_flight.pop(fut)
                    rec = fut.result()
                    record_cb(rec, tag)
                    if check_halt(rec):
                        continue
                    last_sys_text = sys_text
                    last_sys_ts = time.perf_counter()
                    for fj in reversed(followups):
                        hit_q.appendleft((fj, "HIT "))
                if not halted:
                    fill_slots()


# ---------------------------------------------------------------------------
# 7. EN Pilot Calibration Report (30%~65% Target Window) & Offline Regrade
# ---------------------------------------------------------------------------


def _classify_pilot_band(pass_rate: float) -> str:
    if pass_rate < PILOT_PASS_RATE_LOW:
        return "TOO_HARD (<30%)"
    if pass_rate > PILOT_PASS_RATE_HIGH:
        return "CEILING_RISK (>65%)"
    return "IN_BAND [30%~65%]"


def _summarize_pilot_bucket(items: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(items)
    n_pass = sum(1 for x in items if x.get("passed") is True)
    n_trunc = sum(1 for x in items if x.get("is_truncated") is True)
    scores = [float(x["score"]) for x in items if isinstance(x.get("score"), (int, float)) and not isinstance(x.get("score"), bool)]
    th_toks = [
        float(x["thinking_tokens"])
        for x in items
        if isinstance(x.get("thinking_tokens"), (int, float)) and not isinstance(x.get("thinking_tokens"), bool)
    ]
    pass_rate = (n_pass / n) if n > 0 else 0.0
    status = _classify_pilot_band(pass_rate)
    return {
        "n": n,
        "passed": n_pass,
        "pass_rate": round(pass_rate, 4),
        "mean_score": round(sum(scores) / len(scores), 3) if scores else None,
        "mean_thinking_tokens": round(sum(th_toks) / len(th_toks), 1) if th_toks else None,
        "trunc_count": n_trunc,
        "in_band": (PILOT_PASS_RATE_LOW <= pass_rate <= PILOT_PASS_RATE_HIGH),
        "status": status,
    }


def evaluate_pilot_calibration(records: list[dict[str, Any]], en_only: bool = True) -> dict[str, Any]:
    """
    Evaluate per-task AND per-track EN baseline Pass@1 against the [30%, 65%] target window.
    Deduplicates by (model_key, task_id, condition, rep) keeping first ok/terminal record.
    """
    dedup: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for r in records:
        if not (r.get("ok") or r.get("terminal")):
            continue
        if en_only:
            cond = str(r.get("condition") or "").upper()
            ctgt = r.get("cot_target")
            is_en = (ctgt == "en") or ("_EN_" in cond) or cond.endswith("_EN")
            if not is_en:
                continue
        k = (str(r.get("model_key")), str(r.get("task_id")), str(r.get("condition")), int(r.get("rep") or 0))
        if k not in dedup:
            dedup[k] = r

    valid_recs = list(dedup.values())
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_track: dict[str, list[dict[str, Any]]] = defaultdict(list)
    task_track: dict[str, str] = {}

    for r in valid_recs:
        tid = str(r.get("task_id", "unknown"))
        trk = str(r.get("track", "unknown"))
        by_task[tid].append(r)
        by_track[trk].append(r)
        task_track[tid] = trk

    track_rank = {t: i for i, t in enumerate(TRACK_ORDER)}
    ordered_tasks = sorted(by_task.keys(), key=lambda tid: (track_rank.get(task_track[tid], 99), tid))
    ordered_tracks = [t for t in TRACK_ORDER if t in by_track] + sorted(
        t for t in by_track.keys() if t not in TRACK_ORDER
    )

    task_summary: dict[str, Any] = {}
    flagged_too_hard: list[str] = []
    flagged_ceiling: list[str] = []
    for tid in ordered_tasks:
        st = _summarize_pilot_bucket(by_task[tid])
        st["track"] = task_track[tid]
        task_summary[tid] = st
        if st["pass_rate"] < PILOT_PASS_RATE_LOW:
            flagged_too_hard.append(tid)
        elif st["pass_rate"] > PILOT_PASS_RATE_HIGH:
            flagged_ceiling.append(tid)

    track_summary: dict[str, Any] = {}
    all_tracks_in_band = bool(ordered_tracks)
    for trk in ordered_tracks:
        st = _summarize_pilot_bucket(by_track[trk])
        st["tasks"] = [tid for tid in ordered_tasks if task_track[tid] == trk]
        track_summary[trk] = st
        if not st["in_band"]:
            all_tracks_in_band = False

    overall = _summarize_pilot_bucket(valid_recs)
    all_tasks_in_band = bool(ordered_tasks) and (not flagged_too_hard) and (not flagged_ceiling)

    return {
        "target_window": [PILOT_PASS_RATE_LOW, PILOT_PASS_RATE_HIGH],
        "tasks": task_summary,
        "tracks": track_summary,
        "overall": overall,
        "flagged_too_hard_tasks": flagged_too_hard,
        "flagged_ceiling_tasks": flagged_ceiling,
        "all_tracks_in_band": all_tracks_in_band,
        "all_tasks_in_band": all_tasks_in_band,
        "n_total": len(valid_recs),
    }


def print_pilot_calibration(records: list[dict[str, Any]], en_only: bool = True) -> dict[str, Any]:
    cal = evaluate_pilot_calibration(records, en_only=en_only)
    print("\n=== CoT-Lang-Bench v5 EN Pilot Calibration Report (Target Pass@1 Window: 30% ~ 65%) ===", flush=True)

    print("\n[Per-Task Calibration]", flush=True)
    print(
        f"{'TaskID':<13} | {'Track':<6} | {'n':>3} | {'Pass':>6} | {'Pass@1':>7} | "
        f"{'MeanScore':>9} | {'ThinkTok':>9} | {'Trunc':>5} | Status",
        flush=True,
    )
    print("-" * 92, flush=True)
    for tid, st in cal["tasks"].items():
        ms = f"{st['mean_score']:.2f}" if st["mean_score"] is not None else "n/a"
        mt = f"{st['mean_thinking_tokens']:.0f}" if st["mean_thinking_tokens"] is not None else "n/a"
        flag = "  " if st["in_band"] else "! "
        print(
            f"{tid:<13} | {st['track']:<6} | {st['n']:>3d} | {st['passed']:>2d}/{st['n']:<3d} | "
            f"{st['pass_rate']*100:>6.1f}% | {ms:>9} | {mt:>9} | {st['trunc_count']:>5d} | {flag}{st['status']}",
            flush=True,
        )

    print("\n[Per-Track Calibration]", flush=True)
    print(
        f"{'Track':<13} | {'n':>3} | {'Pass':>6} | {'Pass@1':>7} | "
        f"{'MeanScore':>9} | {'ThinkTok':>9} | {'Trunc':>5} | Status",
        flush=True,
    )
    print("-" * 83, flush=True)
    for trk, st in cal["tracks"].items():
        ms = f"{st['mean_score']:.2f}" if st["mean_score"] is not None else "n/a"
        mt = f"{st['mean_thinking_tokens']:.0f}" if st["mean_thinking_tokens"] is not None else "n/a"
        flag = "  " if st["in_band"] else "! "
        print(
            f"{trk:<13} | {st['n']:>3d} | {st['passed']:>2d}/{st['n']:<3d} | "
            f"{st['pass_rate']*100:>6.1f}% | {ms:>9} | {mt:>9} | {st['trunc_count']:>5d} | {flag}{st['status']}",
            flush=True,
        )
    ov = cal["overall"]
    ms_o = f"{ov['mean_score']:.2f}" if ov["mean_score"] is not None else "n/a"
    mt_o = f"{ov['mean_thinking_tokens']:.0f}" if ov["mean_thinking_tokens"] is not None else "n/a"
    print("-" * 83, flush=True)
    print(
        f"{'ALL':<13} | {ov['n']:>3d} | {ov['passed']:>2d}/{ov['n']:<3d} | "
        f"{ov['pass_rate']*100:>6.1f}% | {ms_o:>9} | {mt_o:>9} | {ov['trunc_count']:>5d} |   {ov['status']}",
        flush=True,
    )

    if cal["flagged_too_hard_tasks"]:
        print(f"[flag] TOO_HARD (<30%): {', '.join(cal['flagged_too_hard_tasks'])}", flush=True)
    if cal["flagged_ceiling_tasks"]:
        print(f"[flag] CEILING_RISK (>65%): {', '.join(cal['flagged_ceiling_tasks'])}", flush=True)
    verdict = (
        "ALL_TASKS_AND_TRACKS_CALIBRATED"
        if (cal["all_tasks_in_band"] and cal["all_tracks_in_band"])
        else ("TRACKS_IN_BAND_SOME_TASKS_FLAGGED" if cal["all_tracks_in_band"] else "CALIBRATION_ATTENTION_NEEDED")
    )
    print(f"[pilot-verdict] {verdict} (total_en_records={cal['n_total']})", flush=True)
    return cal


def regrade_jsonl(
    jsonl_path: Path | str,
    grade_fn: Callable[[str, str], dict[str, Any]],
    tasks: list[dict[str, Any]],
    conditions: dict[str, Any],
    out_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Offline re-grade & telemetry refresh without calling any API."""
    src = Path(jsonl_path)
    if not src.exists():
        raise FileNotFoundError(f"JSONL file not found for --regrade: {src}")
    dst = Path(out_path) if out_path else src
    task_ctx_map = build_task_nlp_context(tasks)
    task_density_map = {t["id"]: t.get("density_group") for t in tasks if t.get("density_group")}

    updated: list[dict[str, Any]] = []
    with open(src, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("task_id") in task_density_map and not rec.get("density_group"):
                rec["density_group"] = task_density_map[rec["task_id"]]
            if rec.get("ok"):
                cond_info = conditions.get(rec.get("condition") or "") or {}
                cot_target = rec.get("cot_target") or cond_info.get("cot_target")
                rec["cot_target"] = cot_target
                txt_tel = compute_text_telemetry(
                    rec.get("thinking") or "",
                    rec.get("final_answer") or "",
                    cot_target=cot_target,
                    task_ctx=task_ctx_map.get(rec.get("task_id") or ""),
                )
                rec.update(txt_tel)
                rec = apply_grading(rec, grade_fn)
            updated.append(rec)

    tmp_dst = dst.with_suffix(dst.suffix + ".regrade.tmp")
    tmp_dst.parent.mkdir(parents=True, exist_ok=True)
    with open(tmp_dst, "w", encoding="utf-8") as f:
        for rec in updated:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp_dst, dst)
    print(f"[regrade] Regraded {len(updated)} records -> {dst}", flush=True)
    return updated


# ---------------------------------------------------------------------------
# 8. Comprehensive Offline Self-Test (`--self-test`)
# ---------------------------------------------------------------------------


def run_self_test() -> None:
    print("=== CoT-Lang-Bench v5 Runner Self-Test ===", flush=True)

    # 1. Verify prompt symmetry on real prompts/prompts_v5.json (64-line v2.2)
    conditions, sym = load_prompts_v5(DEFAULT_PROMPTS_PATH)
    assert sym["ok"] and sym["protocol_version"] == "v2.2"
    assert sym["system_lines_en"] == 64 and sym["system_lines_zh"] == 64
    assert sym["v21_clause_removed"] is True
    print(
        f"[PASS 1/7] verify_symmetry (v2.2): 64/64 lines, {sym['clauses_verified']} symmetric clauses, "
        f"MM suffix & SHA-256 stats OK, retired v2.1 clause absent",
        flush=True,
    )

    # 2. Verify hard policy guards (ban deepseek-v4-pro, default & cap max_tokens=65536)
    assert MODEL_PROFILES["deepseek-flash-high"]["max_tokens"] == 65536
    assert MODEL_PROFILES["minimax-m4-high"]["max_tokens"] == 65536
    for bad_prof in (
        {"provider": "deepseek", "model": "deepseek-v4-pro", "max_tokens": 65536},
        {"provider": "deepseek", "model": "deepseek-flash", "max_tokens": 65537},
        {"provider": "minimax-cn", "model": "MiniMax-M4", "max_tokens": 131072},
    ):
        try:
            enforce_policy_guards(bad_prof)
            raise AssertionError(f"Policy guard failed to reject {bad_prof}")
        except ValueError:
            pass
    for ok_prof in (
        {"provider": "deepseek", "model": "deepseek-flash", "max_tokens": 32768},
        {"provider": "deepseek", "model": "deepseek-flash", "max_tokens": 65536},
        {"provider": "minimax-cn", "model": "MiniMax-M4", "max_tokens": 65536},
    ):
        enforce_policy_guards(ok_prof)
    print("[PASS 2/7] enforce_policy_guards: deepseek-v4-pro banned, default=65536 cap=65536 enforced", flush=True)

    # 3. Verify env-var key priority without printing any key or touching live creds
    saved_ds = os.environ.get("DEEPSEEK_API_KEY")
    saved_mm = os.environ.get("MINIMAX_API_KEY")
    try:
        os.environ["DEEPSEEK_API_KEY"] = "__TEST_DS_SENTINEL__"
        os.environ["MINIMAX_API_KEY"] = "__TEST_MM_SENTINEL__"
        assert load_deepseek_key() == "__TEST_DS_SENTINEL__"
        assert load_minimax_key() == "__TEST_MM_SENTINEL__"
    finally:
        if saved_ds is None:
            os.environ.pop("DEEPSEEK_API_KEY", None)
        else:
            os.environ["DEEPSEEK_API_KEY"] = saved_ds
        if saved_mm is None:
            os.environ.pop("MINIMAX_API_KEY", None)
        else:
            os.environ["MINIMAX_API_KEY"] = saved_mm
    print("[PASS 3/7] key loaders: env-var priority verified (zero plaintext logged)", flush=True)

    # 4. Verify OpenAI (DeepSeek) & Anthropic (MiniMax) body parsing + white-box logprobs & drift
    mock_rc_lps = []
    for i in range(20):
        tok = "需要" if i % 2 == 0 else "分析"
        mock_rc_lps.append({
            "token": tok,
            "logprob": -0.15,
            "top_logprobs": [
                {"token": tok, "logprob": -0.15},
                {"token": "先", "logprob": -2.30},
                {"token": "We", "logprob": -3.90},
                {"token": "，", "logprob": -4.20},
                {"token": "这", "logprob": -4.60},
            ],
        })
    ds_body = {
        "model": "deepseek-flash",
        "usage": {
            "prompt_tokens": 2000,
            "prompt_cache_hit_tokens": 1600,
            "completion_tokens": 500,
            "completion_tokens_details": {"reasoning_tokens": 350},
        },
        "choices": [{
            "finish_reason": "stop",
            "message": {
                "reasoning_content": (
                    "首先核对数据结构与边界条件。\n"
                    "检查事务回滚路径与版本号递增逻辑即可闭合。\n"
                    "```python\nclass Store:\n    def put(self, k, v):\n        pass\n```\n"
                    "最后确认所有边界条件已覆盖，立即输出正文。"
                ),
                "content": "修复方案如下，所有边界均已通过校验。\n```python\nclass Store:\n    pass\n```",
            },
            "logprobs": {"reasoning_content": mock_rc_lps, "content": []},
        }],
    }
    ds_job = {
        "model_key": "deepseek-flash-high",
        "task_id": "v5_code_01",
        "track": "code",
        "condition": "V5_ZH_Protocol",
        "cot_target": "zh",
        "rep": 1,
    }
    ds_rec, ds_err = parse_provider_body(ds_job, MODEL_PROFILES["deepseek-flash-high"], ds_body, 12.34, 1, True)
    assert ds_err is None and ds_rec is not None and ds_rec["schema_version"] == 5
    assert ds_rec["dominant_cot_lang"] == "zh" and ds_rec["cot_zh_clean"] >= 0.70
    assert ds_rec["early_drift_pos"] is None
    assert ds_rec["cache_hit_ratio"] == 0.8
    assert ds_rec["t0_p_zh"] is not None and ds_rec["t0_p_zh"] > 0.90
    assert isinstance(ds_rec["decile_entropy"], dict) and len(ds_rec["decile_entropy"]) == 10
    assert isinstance(ds_rec["decile_p_zh"], dict) and len(ds_rec["decile_p_zh"]) == 10

    drifted_tel = compute_text_telemetry(
        "首先我们来分析这道题的约束条件。\nNow let us switch to English reasoning because it feels easier.\n"
        "We should check all the boundary cases carefully before writing the final answer.",
        "最终结论是 42。",
        cot_target="zh",
    )
    assert drifted_tel["zh_to_en_drift"] is True
    assert drifted_tel["early_drift_pos"] is not None and 0.0 <= drifted_tel["early_drift_pos"] < 1.0

    mid_drifted_tel = compute_text_telemetry(
        "首先我们来分析这道题的约束条件。\n接着核对边界规模与不变量。\n"
        "Now let us switch to English reasoning because it feels easier.\n"
        "We should check all the boundary cases carefully before writing the final answer.",
        "最终结论是 42。",
        cot_target="zh",
    )
    assert mid_drifted_tel["zh_to_en_drift"] is True
    assert mid_drifted_tel["early_drift_pos"] is not None and 0.0 < mid_drifted_tel["early_drift_pos"] < 1.0

    # Regression test (Pilot v5_code_03 false-positive fix):
    # Pure-ZH CoT containing fenced Python blocks & Python `#` English comments must NOT trigger drift,
    # while `cot_zh_raw` remains computed on the unmodified thinking text.
    zh_with_en_code_comments = (
        "## 一、先核对二级索引重建与快照一致性\n"
        "我们需要确认事务提交历史在活跃快照下不会丢失旧版本记录。\n"
        "```python\n"
        "def create_index(self, spec, storage, latest_ts: int) -> None:\n"
        "    # Rebuild the full committed history so that every still-active snapshot\n"
        "    # (including ones older than the index itself) sees a consistent view.\n"
        "    for pk, chain in storage.iter_all_history():\n"
        "        pass  # handle empty chains cleanly when no history exists\n"
        "```\n"
        "另外对于裸露的代码片段也检查一下边界条件：\n"
        "    # Check whether the tombstone marker should invalidate previous field postings.\n"
        "    # We must not drop versions that remain visible to older active readers.\n"
        "# Make sure the final patch preserves all existing method signatures.\n"
        "最后确认所有单元测试与压力场景均满足一致性不变量，准备输出中文修复方案。"
    )
    reg_tel = compute_text_telemetry(zh_with_en_code_comments, "已完成修复并通过全部校验。", cot_target="zh")
    expected_raw = metrics_v3.count_lang_units(zh_with_en_code_comments, strip_code=False)["zh_char_ratio"]
    assert reg_tel["cot_zh_raw"] == expected_raw, f"cot_zh_raw changed: {reg_tel['cot_zh_raw']} != {expected_raw}"
    assert reg_tel["cot_zh_clean"] > reg_tel["cot_zh_raw"], "cot_zh_clean should strip code/comments while raw stays untouched"
    assert reg_tel["dominant_cot_lang"] == "zh", f"Expected dominant zh, got {reg_tel['dominant_cot_lang']}"
    assert reg_tel["zh_to_en_drift"] is False, f"False-positive zh_to_en_drift on code comments: {reg_tel}"
    assert reg_tel["early_drift_pos"] is None, f"False-positive early_drift_pos on code comments: {reg_tel}"
    assert reg_tel["any_drift"] is False, f"False-positive any_drift on code comments: {reg_tel}"
    # Verify offset preservation: masked string must have exact same length as original
    assert len(strip_code_and_py_comments_preserve_offsets(zh_with_en_code_comments)) == len(zh_with_en_code_comments)

    mm_payload = build_anthropic_payload(
        {"system_prompt": conditions["V5_ZH_Protocol_MM"]["system_prompt"], "user_prompt": "测试题面"},
        MODEL_PROFILES["minimax-m4-high"],
        stream=True,
    )
    assert mm_payload["max_tokens"] == 65536
    assert mm_payload["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert mm_payload["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}

    mm_body = {
        "model": "MiniMax-M4",
        "stop_reason": "max_tokens",
        "usage": {
            "input_tokens": 200,
            "cache_read_input_tokens": 1800,
            "cache_creation_input_tokens": 0,
            "output_tokens": 65536,
            "output_tokens_details": {"thinking_tokens": 65536},
        },
        "content": [
            {"type": "thinking", "thinking": "We need to analyze the problem carefully and check every single edge case."},
        ],
    }
    mm_job = {
        "model_key": "minimax-m4-high",
        "task_id": "v5_math_01",
        "track": "math",
        "condition": "V5_EN_Protocol_MM",
        "cot_target": "en",
        "rep": 1,
    }
    mm_rec, mm_err = parse_provider_body(mm_job, MODEL_PROFILES["minimax-m4-high"], mm_body, 140.0, 1, True)
    assert mm_err is None and mm_rec is not None and mm_rec["schema_version"] == 5
    assert mm_rec["is_truncated"] is True and mm_rec["is_empty_answer"] is True
    assert mm_rec["dominant_cot_lang"] == "en"
    assert mm_rec["input_tokens"] == 2000 and mm_rec["cache_hit_ratio"] == 0.9
    print("[PASS 4/7] DeepSeek/MiniMax telemetry, logprobs deciles (d0..d9), drift & dual cache_control OK", flush=True)

    # 5. Verify canonical v5 telemetry schema completeness
    required_fields = [
        "schema_version", "run_id", "task_id", "track", "model_key", "condition", "rep",
        "ok", "terminal", "error", "finish_reason", "is_truncated", "is_empty_answer",
        "score", "passed", "pass1_score", "pass2_score", "passed_cases", "total_cases",
        "input_tokens", "thinking_tokens", "output_tokens", "cache_read_tokens", "cache_hit_ratio", "elapsed_s",
        "cot_zh_raw", "cot_zh_clean", "dominant_cot_lang", "early_drift_pos",
        "answer_zh_clean", "cot_code_share", "cot_draft_rewrites",
        "t0_p_zh", "mean_entropy_bits", "chosen_nll", "decile_entropy", "decile_p_zh",
    ]
    mock_grade_fn = lambda tid, ans: {
        "task_id": tid, "score": 10.0, "passed": True,
        "pass1_score": 8.0, "pass2_score": 2.0, "passed_cases": 12, "total_cases": 12,
        "error": None, "details": ["all_ok"],
    }
    ds_rec = apply_grading(ds_rec, mock_grade_fn)
    mm_rec = apply_grading(mm_rec, mock_grade_fn)
    assert ds_rec["score"] == 10.0 and ds_rec["passed"] is True
    assert mm_rec["score"] == 0.0 and mm_rec["passed"] is False and mm_rec["grade_error"] == "empty_answer"
    for rec_label, rec_obj in (("deepseek", ds_rec), ("minimax", mm_rec)):
        missing = [k for k in required_fields if k not in rec_obj]
        assert not missing, f"{rec_label} record missing fields: {missing}"
    print(f"[PASS 5/7] canonical v5 telemetry schema ({len(required_fields)} mandatory fields) verified", flush=True)

    # 6. Verify Zero-Survivorship Resume & --regrade round-trip
    with tempfile.TemporaryDirectory(prefix="cot_v5_runner_test_") as td:
        jp = Path(td) / "runs.jsonl"
        transient_fail = make_failed_record(ds_job, MODEL_PROFILES["deepseek-flash-high"], True, 2, 503, "HTTP 503", False)
        transient_fail["rep"] = 2
        timeout_fail = make_failed_record(ds_job, MODEL_PROFILES["deepseek-flash-high"], True, 2, 408, "Wall-clock timeout", True)
        timeout_fail["rep"] = 3
        with open(jp, "w", encoding="utf-8") as f:
            f.write(json.dumps(ds_rec, ensure_ascii=False) + "\n")
            f.write(json.dumps(mm_rec, ensure_ascii=False) + "\n")
            f.write(json.dumps(transient_fail, ensure_ascii=False) + "\n")
            f.write(json.dumps(timeout_fail, ensure_ascii=False) + "\n")
        done = load_completed_keys(jp)
        assert ("deepseek-flash-high", "v5_code_01", "V5_ZH_Protocol", 1) in done
        assert ("minimax-m4-high", "v5_math_01", "V5_EN_Protocol_MM", 1) in done
        assert ("deepseek-flash-high", "v5_code_01", "V5_ZH_Protocol", 2) not in done
        assert ("deepseek-flash-high", "v5_code_01", "V5_ZH_Protocol", 3) in done

        regraded = regrade_jsonl(jp, mock_grade_fn, MOCK_V5_TASKS, conditions)
        assert len(regraded) == 4 and regraded[0]["score"] == 10.0 and regraded[1]["score"] == 0.0 and regraded[3]["score"] == 0.0
    print("[PASS 6/7] zero-survivorship resume & --regrade round-trip OK", flush=True)

    # 7. Verify --pilot-en calibration report (per-task + per-track, 30%~65% flagging)
    synth_pilot_en: list[dict[str, Any]] = []
    # math_01: 1/2 = 50% (IN_BAND), math_02: 2/2 = 100% (CEILING_RISK), math_03: 0/2 = 0% (TOO_HARD) -> math track 3/6 = 50% (IN_BAND)
    # code_01: 1/2 = 50% (IN_BAND), code_02: 1/2 = 50% (IN_BAND), code_03: 1/2 = 50% (IN_BAND) -> code track 3/6 = 50% (IN_BAND)
    # audit_01: 2/2 = 100%, audit_02: 2/2 = 100%, audit_03: 1/2 = 50% -> audit track 5/6 = 83.3% (CEILING_RISK)
    pass_pattern = {
        ("v5_math_01", "math"): [True, False],
        ("v5_math_02", "math"): [True, True],
        ("v5_math_03", "math"): [False, False],
        ("v5_code_01", "code"): [True, False],
        ("v5_code_02", "code"): [True, False],
        ("v5_code_03", "code"): [True, False],
        ("v5_audit_01", "audit"): [True, True],
        ("v5_audit_02", "audit"): [True, True],
        ("v5_audit_03", "audit"): [True, False],
    }
    for (tid, trk), outcomes in pass_pattern.items():
        for rep_i, passed in enumerate(outcomes, start=1):
            synth_pilot_en.append({
                "model_key": "deepseek-flash-high",
                "task_id": tid,
                "track": trk,
                "condition": "V5_EN_Protocol",
                "cot_target": "en",
                "rep": rep_i,
                "ok": True,
                "terminal": True,
                "passed": passed,
                "score": 10.0 if passed else 5.5,
                "thinking_tokens": 14000 if passed else 22000,
                "is_truncated": False,
            })
    # Also inject a ZH record to verify en_only=True ignores non-EN runs!
    synth_pilot_en.append({
        "model_key": "deepseek-flash-high",
        "task_id": "v5_math_03",
        "track": "math",
        "condition": "V5_ZH_Protocol",
        "cot_target": "zh",
        "rep": 1,
        "ok": True,
        "terminal": True,
        "passed": True,
        "score": 10.0,
        "thinking_tokens": 9000,
        "is_truncated": False,
    })
    cal = print_pilot_calibration(synth_pilot_en, en_only=True)
    assert cal["n_total"] == 18
    assert cal["flagged_too_hard_tasks"] == ["v5_math_03"]
    assert cal["flagged_ceiling_tasks"] == ["v5_math_02", "v5_audit_01", "v5_audit_02"]
    assert cal["tracks"]["math"]["in_band"] is True
    assert cal["tracks"]["code"]["in_band"] is True
    assert cal["tracks"]["audit"]["in_band"] is False and "CEILING_RISK" in cal["tracks"]["audit"]["status"]
    grader_present = DEFAULT_GRADER_PATH.exists()
    print(f"[PASS 7/7] --pilot-en calibration (30%~65% per-task & per-track flagging) OK (grader_v5.py present={grader_present})", flush=True)
    print("=== ALL 7/7 V5 RUNNER SELF-TESTS PASSED ===", flush=True)


# ---------------------------------------------------------------------------
# 9. CLI Entrypoint
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="CoT-Lang-Bench v5 SSE Streaming Runner with White-Box Logprobs & EN Pilot Calibrator"
    )
    parser.add_argument("--tasks", default="", help="Path to tasks JSON OR comma-separated task IDs filter")
    parser.add_argument("--tasks-file", default=str(DEFAULT_TASKS_PATH), help="Explicit path to tasks_v5_pilot.json or tasks_v5_formal.json")
    parser.add_argument("--prompts", default=str(DEFAULT_PROMPTS_PATH), help="Path to prompts_v5.json")
    parser.add_argument("--grader", default=str(DEFAULT_GRADER_PATH), help="Path to benchmarks/v5/grader_v5.py")
    parser.add_argument("--tracks", default="", help="Comma-separated track filter (math,code,audit)")
    parser.add_argument("--models", default="deepseek-flash-high,minimax-m4-high", help="Comma-separated model keys")
    parser.add_argument("--conditions", default="auto", help="Comma-separated condition names or 'auto' for defaults")
    parser.add_argument("--reps", type=int, default=0, help="Repetitions per (model, task, condition); default 1 for --pilot-en, 2 otherwise")
    parser.add_argument("--workers", type=int, default=4, help="Max concurrent workers per provider lane")
    parser.add_argument("--max-tokens", type=int, default=0, help="Override max_tokens (default 65536, hard cap 65536)")
    parser.add_argument("--output", default="", help="Output JSONL path (default: data/v5/pilot_en_runs.jsonl or data/v5/formal_runs.jsonl)")
    parser.add_argument(
        "--pilot-en",
        action="store_true",
        help="EN-only Pilot calibration mode across ALL tasks in task file -> prints 30%%~65%% per-task & per-track report",
    )
    parser.add_argument("--dry-run", action="store_true", help="Verify symmetry & print execution plan with 0 API calls")
    parser.add_argument("--regrade", action="store_true", help="Offline re-grade existing JSONL records without API calls")
    parser.add_argument("--self-test", action="store_true", help="Run full offline self-test suite")
    parser.add_argument("--no-stream", action="store_true", help="Disable SSE streaming (not recommended)")
    parser.add_argument("--stream-read-timeout", type=int, default=300)
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--max-retries", type=int, default=4)
    parser.add_argument("--timeout-max-retries", type=int, default=1)
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return

    # Always verify prompt symmetry before doing anything else
    conditions, sym = load_prompts_v5(args.prompts)
    print(
        f"[symmetry] OK protocol={sym['protocol_version']} lines={sym['system_lines_en']}/{sym['system_lines_zh']} "
        f"clauses={sym['clauses_verified']} v21_removed={sym['v21_clause_removed']}",
        flush=True,
    )

    # Smart handling of --tasks (supports either JSON file path or comma-separated task IDs)
    tasks_file = Path(args.tasks_file)
    task_id_filter: list[str] | None = None
    if args.tasks:
        cand_path = Path(args.tasks)
        if args.tasks.lower().endswith(".json") or cand_path.exists():
            tasks_file = cand_path
        else:
            task_id_filter = [x.strip() for x in args.tasks.split(",") if x.strip()]

    output_path = Path(args.output) if args.output else (DEFAULT_PILOT_EN_OUTPUT if args.pilot_en else DEFAULT_FORMAL_OUTPUT)

    # Offline --regrade mode
    if args.regrade:
        all_tasks, _ = load_tasks_v5(tasks_file, allow_mock_if_missing=True)
        grade_fn = load_grader_fn(args.grader)
        if grade_fn is None:
            raise FileNotFoundError(f"Cannot --regrade: grader not found at {args.grader}")
        updated = regrade_jsonl(output_path, grade_fn, all_tasks, conditions)
        if args.pilot_en:
            print_pilot_calibration(updated, en_only=True)
        return

    all_tasks, used_mock = load_tasks_v5(tasks_file, allow_mock_if_missing=args.dry_run)
    task_ctx_map = build_task_nlp_context(all_tasks)

    # Track & task selection (--pilot-en runs ALL tasks in the task file!)
    selected_tasks = list(all_tasks)
    if args.tracks:
        allowed_tracks = {x.strip() for x in args.tracks.split(",") if x.strip()}
        selected_tasks = [t for t in selected_tasks if t.get("track") in allowed_tracks]
    if task_id_filter is not None:
        by_id = {t["id"]: t for t in selected_tasks}
        missing = [tid for tid in task_id_filter if tid not in by_id]
        if missing:
            raise ValueError(f"Requested task_ids not found: {missing}")
        selected_tasks = [by_id[tid] for tid in task_id_filter]

    if not selected_tasks:
        raise ValueError("No tasks selected after filtering.")

    model_keys = [m.strip() for m in args.models.split(",") if m.strip()]
    explicit_conds = (
        None
        if (not args.conditions or args.conditions.strip().lower() == "auto")
        else [c.strip() for c in args.conditions.split(",") if c.strip()]
    )
    reps = args.reps if args.reps > 0 else (1 if args.pilot_en else 2)
    done_keys = load_completed_keys(output_path)

    provider_batches: dict[str, list[dict[str, Any]]] = defaultdict(list)
    total_expected = 0
    total_pending = 0

    for mk in model_keys:
        if mk not in MODEL_PROFILES:
            raise ValueError(f"Unknown model key '{mk}'. Allowed: {sorted(MODEL_PROFILES.keys())}")
        profile = dict(MODEL_PROFILES[mk])
        if args.max_tokens > 0:
            profile["max_tokens"] = args.max_tokens
        enforce_policy_guards(profile)

        if explicit_conds is not None:
            cond_list = list(explicit_conds)
        elif args.pilot_en:
            cond_list = [profile["pilot_en_condition"]]
        else:
            cond_list = list(profile["default_conditions"])

        for cn in cond_list:
            if cn not in conditions:
                raise ValueError(f"Unknown condition '{cn}'. Available: {sorted(conditions.keys())}")
            cinfo = conditions[cn]
            if args.pilot_en and cinfo.get("cot_target") != "en":
                raise ValueError(f"--pilot-en requires EN conditions only; got {cn!r} (cot_target={cinfo.get('cot_target')!r})")
            task_queues: list[tuple[str, list[dict[str, Any]]]] = []
            for t in selected_tasks:
                total_expected += reps
                user_text = t["prompt"] + (cinfo.get("user_suffix") or "")
                jlist: list[dict[str, Any]] = []
                for rep in range(1, reps + 1):
                    if (mk, t["id"], cn, rep) in done_keys:
                        continue
                    jlist.append({
                        "model_key": mk,
                        "task_id": t["id"],
                        "track": t.get("track", "unknown"),
                        "density_group": t.get("density_group"),
                        "condition": cn,
                        "cot_target": cinfo.get("cot_target"),
                        "system_prompt": cinfo["system_prompt"],
                        "user_prompt": user_text,
                        "rep": rep,
                    })
                if jlist:
                    task_queues.append((t["id"], jlist))
                    total_pending += len(jlist)
            if task_queues:
                provider_batches[profile["provider"]].append({
                    "model_key": mk,
                    "condition": cn,
                    "profile": profile,
                    "task_queues": task_queues,
                })

    for prov in list(provider_batches.keys()):
        provider_batches[prov] = chain_batches_by_system_prompt(provider_batches[prov])

    mode_str = "PILOT-EN-CALIBRATION" if args.pilot_en else "FORMAL-V5"
    dg_counts = Counter(t.get("density_group") for t in selected_tasks if t.get("density_group"))
    dg_str = f" density={dict(sorted(dg_counts.items()))}" if dg_counts else ""
    print(
        f"[plan] mode={mode_str} tasks={len(selected_tasks)} mock_tasks={used_mock}{dg_str} stream={not args.no_stream} "
        f"output={output_path} expected={total_expected} already_done={len(done_keys)} pending={total_pending} "
        f"workers={args.workers}",
        flush=True,
    )

    if args.dry_run:
        grader_ok = Path(args.grader).exists()
        print(f"[dry-run] grader_v5.py available={grader_ok} ({args.grader})", flush=True)
        for prov, batches in provider_batches.items():
            p_total = sum(len(jl) for b in batches for _, jl in b["task_queues"])
            print(f"\n  === Provider Lane: {prov} (workers={args.workers}, pending={p_total}) ===", flush=True)
            prev_sys = None
            for b in batches:
                sys_s = b["task_queues"][0][1][0]["system_prompt"]
                reuses = (sys_s == prev_sys)
                prev_sys = sys_s
                b_cnt = sum(len(jl) for _, jl in b["task_queues"])
                prof = b["profile"]
                t_ids = ",".join(tid for tid, _ in b["task_queues"][:9]) + ("..." if len(b["task_queues"]) > 9 else "")
                print(
                    f"    batch: {b['model_key']:19s} | {b['condition']:18s} | eff={prof['effort']:4s} | "
                    f"max_tok={prof['max_tokens']:5d} | lp={str(prof['capture_logprobs']):5s} | n={b_cnt:3d} | "
                    f"sys_chain={'REUSE_HOT' if reuses else 'WARM_FIRST'} | tasks=[{t_ids}]",
                    flush=True,
                )
        return

    if total_pending == 0:
        print("[done] All scheduled jobs already completed (zero-survivorship resume).", flush=True)
        if args.pilot_en and output_path.exists():
            with open(output_path, "r", encoding="utf-8") as f:
                recs = [json.loads(line) for line in f if line.strip()]
            print_pilot_calibration(recs, en_only=True)
        return

    grade_fn = load_grader_fn(args.grader)
    if grade_fn is None:
        print(f"[warn] Grader not found at {args.grader}; runs will persist with score=None (use --regrade later).", flush=True)

    keys_by_provider: dict[str, str] = {}
    for prov in provider_batches.keys():
        if prov == "deepseek":
            k = load_deepseek_key()
            if not k:
                print("[fatal] DEEPSEEK_API_KEY not found in environment variables", file=sys.stderr)
                sys.exit(2)
            keys_by_provider[prov] = k
        elif prov == "minimax-cn":
            k = load_minimax_key()
            if not k:
                print("[fatal] MINIMAX_API_KEY / MINIMAX_CN_API_KEY not found in environment variables", file=sys.stderr)
                sys.exit(2)
            keys_by_provider[prov] = k

    output_path.parent.mkdir(parents=True, exist_ok=True)
    write_lock = threading.Lock()
    cfg = {
        "stream": not args.no_stream,
        "stream_read_timeout": args.stream_read_timeout,
        "max_retries": args.max_retries,
        "timeout_max_retries": args.timeout_max_retries,
        "timeout": args.timeout,
    }

    counters = {"completed": 0, "succeeded": 0, "failed": 0}
    t_start = time.perf_counter()

    def record_result(rec: dict[str, Any], phase_tag: str) -> None:
        with write_lock:
            counters["completed"] += 1
            comp = counters["completed"]
            if rec["ok"]:
                counters["succeeded"] += 1
            else:
                counters["failed"] += 1

            with open(output_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()

            status_tag = "OK" if rec["ok"] else ("TERM_FAIL" if rec.get("terminal") else "FAIL")
            trunc_tag = " [TRUNC]" if rec.get("is_truncated") else ""
            sc_s = f"{rec['score']:.1f}" if isinstance(rec.get("score"), (int, float)) else "n/a"
            ent_s = f" H={rec['mean_entropy_bits']:.3f}" if isinstance(rec.get("mean_entropy_bits"), (int, float)) else ""
            print(
                f"[{comp:3d}/{total_pending}] {status_tag}{trunc_tag} ({phase_tag}) "
                f"{rec['model_key']:19s} | {rec['task_id']:11s} | {rec['condition']:18s} | r{rec['rep']} | "
                f"sc={sc_s:>4s} dom={rec['dominant_cot_lang']:<5s} th={rec['thinking_tokens']} "
                f"hit={rec['cache_hit_ratio']*100:4.1f}%{ent_s} t={rec['elapsed_s']}s"
                + (f" err={rec['error']}" if not rec["ok"] else ""),
                flush=True,
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(provider_batches))) as lane_ex:
        lane_futs = {
            lane_ex.submit(
                run_provider_lane,
                prov,
                batches,
                keys_by_provider[prov],
                args.workers,
                cfg,
                grade_fn,
                task_ctx_map,
                record_result,
            ): prov
            for prov, batches in provider_batches.items()
        }
        for fut in concurrent.futures.as_completed(lane_futs):
            fut.result()

    total_s = round(time.perf_counter() - t_start, 2)
    print(
        f"\n[summary] finished={counters['completed']} succeeded={counters['succeeded']} "
        f"failed={counters['failed']} wall_time={total_s}s output={output_path}",
        flush=True,
    )

    if args.pilot_en and output_path.exists():
        with open(output_path, "r", encoding="utf-8") as f:
            all_recs = [json.loads(line) for line in f if line.strip()]
        print_pilot_calibration(all_recs, en_only=True)

    if counters["failed"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
