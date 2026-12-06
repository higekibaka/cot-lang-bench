#!/usr/bin/env python3
"""
Phase-3 Dual-Model Streaming, Cache-Keepalive & White-Box Telemetry Benchmark Runner.

Upgrades over Phase-2 runner:
1. 128K-192K Effort Profiles & Hard Caps:
   - deepseek-flash-high : effort="high",  max_tokens=131072, logprobs=True, top_logprobs=5
   - deepseek-flash-max  : effort="max",   max_tokens=196608, logprobs=True, top_logprobs=5
   - minimax-m4-high     : effort="high",  max_tokens=131072, dual_cache_control=True
   - minimax-m4-xhigh    : effort="xhigh", max_tokens=131072, dual_cache_control=True
   - minimax-m4-max      : effort="max",   max_tokens=131072, dual_cache_control=True
   - Hard policy guard: forbids any DeepSeek Pro model (`deepseek-v4-pro`) and caps
     max_tokens <= 196608 by default to prevent runaway 393K loop latency/cost.
2. SSE Streaming by Default (--no-stream opt-out):
   - Eliminates gateway idle-timeout drops on 10+ minute 128K-192K runs.
   - DeepSeek OpenAI SSE (`stream=True`, `stream_options={"include_usage": True}`) preserves
     100% of `reasoning_content`, `content`, `usage` (including cache hit/miss), and
     token-level `logprobs.reasoning_content` + `logprobs.content`.
   - MiniMax Anthropic SSE (`stream=True`) preserves `thinking_delta`, `text_delta`,
     `stop_reason`, and full `usage` (including cache creation/read + `thinking_tokens`).
   - Incomplete mid-stream disconnects (missing finish_reason/stop_reason) are treated as
     retryable transport errors rather than silently saved as ok=True.
3. DeepSeek White-Box Logprobs Telemetry:
   - Extracts `first_reasoning_logprobs` (first 5 tokens) & `first_content_logprobs` (first 3)
     AND full-trace 10-decile `reasoning_logprobs_summary` (mean P_zh, P_en, chosen CJK rate,
     top-5 Shannon entropy in bits, chosen NLL, and EN-switch risk count per decile d0..d9).
4. H2 Zero-Survivorship Resume, Probe/Formal Isolation & Held-Out Guard:
   - Any `ok=True` (including truncated/empty) or `terminal=True` timeout record is final.
   - `--stage2-probe` auto-routes to `results/stage2_probe_runs.jsonl`, forbids writing to
     `formal_runs.jsonl`/`raw_runs.jsonl`, and automatically excludes `f3_zh_holdout`.
   - Automatic system-prompt chaining inside each provider lane so byte-identical conditions
     (e.g., C3_SOTA_Falsify -> C4_SOTA_HybridUser) maximize cross-condition Prompt Cache hits.
"""
import argparse
import concurrent.futures
import json
import math
import os
import pathlib
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_TASKS_PATH = os.path.join(REPO_ROOT, "benchmarks", "v3", "tasks_v3.json")
DEFAULT_PROMPTS_PATH = os.path.join(REPO_ROOT, "prompts", "prompts_v3.json")
DEFAULT_PROBE_OUTPUT_PATH = os.path.join(REPO_ROOT, "data", "v3", "stage2_probe_runs.jsonl")
DEFAULT_FORMAL_OUTPUT_PATH = os.path.join(REPO_ROOT, "data", "v3", "formal_runs.jsonl")

HELDOUT_TASK_IDS = {"f3_zh_holdout"}
MAX_ALLOWED_TOKENS_CAP = 196608

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
EN_ALPHA_RE = re.compile(r"[A-Za-z]")
EN_WORD_TOK_RE = re.compile(r"^[ \t\n]*[A-Za-z]{2,}(?:'[A-Za-z]+)?$")

# Faster / anchor tasks first for initial system-cache warm-up
WARMUP_TASK_PRIORITY = ["v2_hard_zh_1", "f3_algo_1", "f3_math_1", "f3_code_1", "f3_zh_holdout"]

# Mock task list used ONLY under --dry-run when bench/tasks_v3.json is not yet present
MOCK_V3_TASKS = [
    {"id": "f3_code_1", "track": "code", "prompt": "[MOCK] Frontier v3 transactional state machine bug audit & patch."},
    {"id": "f3_math_1", "track": "math", "prompt": "[MOCK] Frontier v3 combinatorial optimization / Bayesian game 5-part proof."},
    {"id": "f3_algo_1", "track": "algo", "prompt": "[MOCK] Frontier v3 algorithmic synthesis + minimal counterexample + Python code."},
    {"id": "v2_hard_zh_1", "track": "zh_audit", "prompt": "[MOCK] Longitudinal anchor hard_zh_1 compliance audit."},
    {"id": "f3_zh_holdout", "track": "zh_holdout", "prompt": "[MOCK] Held-out generalization Chinese audit (excluded from Stage 2 probe)."},
]

MODEL_PROFILES = {
    "deepseek-flash-high": {
        "provider": "deepseek",
        "protocol": "openai",
        "endpoint": "https://api.deepseek.com/v1/chat/completions",
        "model": "deepseek-flash",
        "effort": "high",
        "max_tokens": 131072,
        "dual_cache_control": False,
        "capture_logprobs": True,
        "default_workers": 6,
    },
    "deepseek-flash-max": {
        "provider": "deepseek",
        "protocol": "openai",
        "endpoint": "https://api.deepseek.com/v1/chat/completions",
        "model": "deepseek-flash",
        "effort": "max",
        "max_tokens": 196608,
        "dual_cache_control": False,
        "capture_logprobs": True,
        "default_workers": 4,
    },
    "minimax-m4-high": {
        "provider": "minimax-cn",
        "protocol": "anthropic",
        "endpoint": "https://api.minimax.cn/anthropic/v1/messages",
        "model": "MiniMax-M4",
        "effort": "high",
        "max_tokens": 131072,
        "dual_cache_control": True,
        "capture_logprobs": False,
        "default_workers": 4,
    },
    "minimax-m4-xhigh": {
        "provider": "minimax-cn",
        "protocol": "anthropic",
        "endpoint": "https://api.minimax.cn/anthropic/v1/messages",
        "model": "MiniMax-M4",
        "effort": "xhigh",
        "max_tokens": 131072,
        "dual_cache_control": True,
        "capture_logprobs": False,
        "default_workers": 4,
    },
    "minimax-m4-max": {
        "provider": "minimax-cn",
        "protocol": "anthropic",
        "endpoint": "https://api.minimax.cn/anthropic/v1/messages",
        "model": "MiniMax-M4",
        "effort": "max",
        "max_tokens": 131072,
        "dual_cache_control": True,
        "capture_logprobs": False,
        "default_workers": 3,
    },
}

# Stage 2 default calibration probe matrix (single-model DeepSeek screening on 4 core tasks; excludes f3_zh_holdout)
# Ordered so C3_SOTA_Falsify -> C4_SOTA_HybridUser chain byte-identical system prompts!
STAGE2_PROBE_SPEC = [
    {"model_key": "deepseek-flash-high", "condition": "C3_SOTA_Falsify", "task_ids": None, "reps": 1},
    {"model_key": "deepseek-flash-high", "condition": "C4_SOTA_HybridUser", "task_ids": None, "reps": 1},
    {"model_key": "deepseek-flash-high", "condition": "C5_SOTA_Compact", "task_ids": None, "reps": 1},
    {"model_key": "deepseek-flash-high", "condition": "C2_V13_Soft", "task_ids": None, "reps": 1},
    {"model_key": "deepseek-flash-high", "condition": "C1_V2_HardRule", "task_ids": None, "reps": 1},
    {"model_key": "deepseek-flash-high", "condition": "C0_EN_Base", "task_ids": None, "reps": 1},
    # Effort calibration slice: deepseek-flash-max (192K) on flagship SOTA vs EN baseline
    {"model_key": "deepseek-flash-max", "condition": "C3_SOTA_Falsify", "task_ids": None, "reps": 1},
    {"model_key": "deepseek-flash-max", "condition": "C0_EN_Base", "task_ids": None, "reps": 1},
]


def load_minimax_key() -> str:
    """Load MiniMax API key strictly from environment variables."""
    return (os.environ.get("MINIMAX_API_KEY") or os.environ.get("MINIMAX_CN_API_KEY") or "").strip()


def load_deepseek_key() -> str:
    """Load DeepSeek API key strictly from environment variables."""
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def enforce_policy_guards(profile: dict):
    if profile["provider"] == "deepseek" and "pro" in profile["model"].lower():
        raise ValueError(f"Policy violation: DeepSeek Pro models are forbidden ({profile['model']})")
    if int(profile.get("max_tokens") or 0) > MAX_ALLOWED_TOKENS_CAP:
        raise ValueError(
            f"Policy violation: max_tokens={profile['max_tokens']} exceeds cap {MAX_ALLOWED_TOKENS_CAP} "
            f"(use 131072 for high/xhigh or 196608 for max)"
        )


def load_tasks(path: str, allow_mock_if_missing: bool = False):
    if not os.path.exists(path):
        if allow_mock_if_missing:
            print(f"[dry-run] {path} not found yet; using mock SPEC v3 task list ({len(MOCK_V3_TASKS)} tasks)", flush=True)
            return list(MOCK_V3_TASKS), True
        raise FileNotFoundError(f"Tasks file not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return data, False
    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        return data["tasks"], False
    raise ValueError(f"Unsupported tasks schema in {path}")


def load_prompts(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    merged = {}
    merged.update(data.get("conditions") or {})
    merged.update(data.get("optional_conditions") or {})
    return merged


def load_completed_keys(output_path: str) -> set:
    """
    H2 Zero-Survivorship Resume:
    Any ok=True record (including max_tokens truncated/empty) OR any terminal=True
    timeout record is final and never resampled on resume.
    """
    done = set()
    if not os.path.exists(output_path):
        return done
    with open(output_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("ok") or rec.get("terminal"):
                mkey = rec.get("model_key") or rec.get("model")
                done.add((mkey, rec["task_id"], rec["condition"], int(rec["rep"])))
    return done


def quick_zh_ratio(text: str):
    if not text:
        return None
    zh = len(CJK_RE.findall(text))
    en = len(EN_ALPHA_RE.findall(text))
    tot = zh + en
    return round(zh / tot, 3) if tot > 0 else None


def is_cjk_token(tok: str) -> bool:
    return bool(tok and CJK_RE.search(tok))


def is_en_word_token(tok: str) -> bool:
    return bool(tok and EN_WORD_TOK_RE.match(tok))


def extract_head_logprobs(lp_list, k: int = 5):
    if not isinstance(lp_list, list) or not lp_list:
        return None
    out = []
    for item in lp_list[:k]:
        if not isinstance(item, dict):
            continue
        lp = item.get("logprob")
        tops = []
        for t in (item.get("top_logprobs") or [])[:5]:
            if not isinstance(t, dict):
                continue
            tlp = t.get("logprob")
            tops.append({
                "token": t.get("token"),
                "logprob": round(tlp, 4) if isinstance(tlp, (int, float)) else None,
                "prob": round(math.exp(tlp), 4) if isinstance(tlp, (int, float)) else None,
            })
        out.append({
            "token": item.get("token"),
            "logprob": round(lp, 4) if isinstance(lp, (int, float)) else None,
            "prob": round(math.exp(lp), 4) if isinstance(lp, (int, float)) else None,
            "top_logprobs": tops,
        })
    return out


def _summarize_lp_slice(items: list) -> dict:
    n = len(items)
    if n == 0:
        return {
            "token_count": 0,
            "mean_p_zh_top5": None,
            "mean_p_en_top5": None,
            "chosen_cjk_rate": None,
            "chosen_en_word_rate": None,
            "mean_entropy_top5_bits": None,
            "mean_chosen_nll": None,
            "en_switch_risk_count": 0,
            "en_switch_risk_rate": None,
        }
    sum_p_zh = 0.0
    sum_p_en = 0.0
    chosen_cjk = 0
    chosen_en = 0
    sum_ent = 0.0
    sum_nll = 0.0
    nll_n = 0
    en_risk = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        tok = item.get("token") or ""
        lp = item.get("logprob")
        if isinstance(lp, (int, float)):
            sum_nll += max(0.0, -float(lp))
            nll_n += 1
        c_is_cjk = is_cjk_token(tok)
        c_is_en = is_en_word_token(tok)
        if c_is_cjk:
            chosen_cjk += 1
        if c_is_en:
            chosen_en += 1

        tops = item.get("top_logprobs") or []
        p_zh = 0.0
        p_en = 0.0
        ent = 0.0
        p_sum = 0.0
        max_en_alt_p = 0.0
        for t in tops:
            if not isinstance(t, dict):
                continue
            tlp = t.get("logprob")
            if not isinstance(tlp, (int, float)):
                continue
            p = math.exp(tlp)
            p_sum += p
            if p > 1e-12:
                ent -= p * math.log2(p)
            ttok = t.get("token") or ""
            if is_cjk_token(ttok):
                p_zh += p
            elif is_en_word_token(ttok):
                p_en += p
                if p > max_en_alt_p:
                    max_en_alt_p = p
        # Account for residual probability mass outside top-5 as a conservative single tail bin
        rem = max(0.0, 1.0 - p_sum)
        if rem > 1e-6:
            ent -= rem * math.log2(rem)

        sum_p_zh += min(1.0, p_zh)
        sum_p_en += min(1.0, p_en)
        sum_ent += ent
        if (not c_is_en) and max_en_alt_p >= 0.05:
            en_risk += 1

    return {
        "token_count": n,
        "mean_p_zh_top5": round(sum_p_zh / n, 4),
        "mean_p_en_top5": round(sum_p_en / n, 4),
        "chosen_cjk_rate": round(chosen_cjk / n, 4),
        "chosen_en_word_rate": round(chosen_en / n, 4),
        "mean_entropy_top5_bits": round(sum_ent / n, 4),
        "mean_chosen_nll": round(sum_nll / nll_n, 4) if nll_n > 0 else None,
        "en_switch_risk_count": en_risk,
        "en_switch_risk_rate": round(en_risk / n, 4),
    }


def _compute_token_p_zh_top5(item: dict):
    """Compute top-5 CJK probability mass P_zh for a single DeepSeek logprobs token entry."""
    if not isinstance(item, dict):
        return None
    p_zh = 0.0
    for t in (item.get("top_logprobs") or [])[:5]:
        if not isinstance(t, dict):
            continue
        tlp = t.get("logprob")
        if isinstance(tlp, (int, float)) and is_cjk_token(t.get("token") or ""):
            p_zh += math.exp(tlp)
    return round(min(1.0, p_zh), 4)


def summarize_deepseek_logprobs(rc_lps: list, ct_lps: list) -> dict:
    """
    Build compact white-box telemetry from full DeepSeek reasoning_content & content logprobs:
      - t=0 & first-language-token P_zh(t=0) (for Pre-Registered H1)
      - overall stats + 10-decile trajectory (d0..d9) for reasoning_content
      - compact summary for content
    """
    out = {
        "reasoning_token_count": len(rc_lps) if isinstance(rc_lps, list) else 0,
        "content_token_count": len(ct_lps) if isinstance(ct_lps, list) else 0,
        "t0_token": None,
        "t0_p_zh_top5": None,
        "first_lang_tok_index": None,
        "first_lang_tok": None,
        "first_lang_tok_p_zh_top5": None,
        "reasoning_overall": None,
        "reasoning_deciles": [],
        "content_overall": None,
    }
    if isinstance(rc_lps, list) and rc_lps:
        if isinstance(rc_lps[0], dict):
            out["t0_token"] = rc_lps[0].get("token")
            out["t0_p_zh_top5"] = _compute_token_p_zh_top5(rc_lps[0])
        chosen_idx = 0
        for idx, item in enumerate(rc_lps[:5]):
            if isinstance(item, dict):
                tok = item.get("token") or ""
                if is_cjk_token(tok) or EN_ALPHA_RE.search(tok):
                    chosen_idx = idx
                    break
        if isinstance(rc_lps[chosen_idx], dict):
            out["first_lang_tok_index"] = chosen_idx
            out["first_lang_tok"] = rc_lps[chosen_idx].get("token")
            out["first_lang_tok_p_zh_top5"] = _compute_token_p_zh_top5(rc_lps[chosen_idx])

        out["reasoning_overall"] = _summarize_lp_slice(rc_lps)
        total = len(rc_lps)
        deciles = []
        for d in range(10):
            s = (d * total) // 10
            e = ((d + 1) * total) // 10
            if e <= s:
                continue
            ds = _summarize_lp_slice(rc_lps[s:e])
            ds["decile"] = d
            ds["token_range"] = [s, e]
            deciles.append(ds)
        out["reasoning_deciles"] = deciles
    if isinstance(ct_lps, list) and ct_lps:
        out["content_overall"] = _summarize_lp_slice(ct_lps)
    return out


def http_post_json(url: str, headers: dict, payload: dict, timeout: int = 1200):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.perf_counter()
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            elapsed = round(time.perf_counter() - t0, 3)
            body = json.loads(raw)
            return True, resp.status, elapsed, body, None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
        elapsed = round(time.perf_counter() - t0, 3)
        return False, e.code, elapsed, None, f"HTTP {e.code}: {raw[:500]}"
    except Exception as e:
        elapsed = round(time.perf_counter() - t0, 3)
        return False, None, elapsed, None, f"{type(e).__name__}: {e}"


def http_post_openai_sse(url: str, headers: dict, payload: dict, read_timeout: int = 300, max_wall_time: int = 1800):
    """Stream OpenAI-compatible SSE (DeepSeek) and reassemble into normalized body dict."""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = dict(headers)
    hdrs["Accept"] = "text/event-stream"
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.perf_counter()
    reasoning_parts = []
    content_parts = []
    rc_lps = []
    ct_lps = []
    tool_calls_count = 0
    usage = None
    finish_reason = None
    resp_model = None
    saw_done = False
    try:
        with opener.open(req, timeout=read_timeout) as resp:
            status = resp.status
            data_lines = []
            for raw_line in resp:
                if (time.perf_counter() - t0) > max_wall_time:
                    elapsed = round(time.perf_counter() - t0, 3)
                    return False, 408, elapsed, None, f"Wall-clock timeout exceeded ({max_wall_time}s)"
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    if not data_lines:
                        continue
                    payload_str = "\n".join(data_lines)
                    data_lines = []
                    if payload_str == "[DONE]":
                        saw_done = True
                        break
                    try:
                        chunk = json.loads(payload_str)
                    except Exception:
                        continue
                    if isinstance(chunk.get("error"), dict):
                        elapsed = round(time.perf_counter() - t0, 3)
                        return False, status, elapsed, None, f"SSE error: {chunk['error']}"
                    if chunk.get("model"):
                        resp_model = chunk["model"]
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if choices:
                        c0 = choices[0]
                        if c0.get("finish_reason"):
                            finish_reason = c0["finish_reason"]
                        delta = c0.get("delta") or {}
                        if delta.get("reasoning_content"):
                            reasoning_parts.append(delta["reasoning_content"])
                        if delta.get("content"):
                            content_parts.append(delta["content"])
                        if delta.get("tool_calls"):
                            tool_calls_count += len(delta["tool_calls"])
                        lp = c0.get("logprobs")
                        if isinstance(lp, dict):
                            if isinstance(lp.get("reasoning_content"), list):
                                rc_lps.extend(lp["reasoning_content"])
                            if isinstance(lp.get("content"), list):
                                ct_lps.extend(lp["content"])
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())

            elapsed = round(time.perf_counter() - t0, 3)
            if not finish_reason or not saw_done or not usage:
                return (
                    False,
                    status,
                    elapsed,
                    None,
                    f"Incomplete OpenAI SSE stream (finish_reason={finish_reason!r}, saw_done={saw_done}, has_usage={bool(usage)})",
                )
            body = {
                "model": resp_model,
                "usage": usage or {},
                "choices": [{
                    "finish_reason": finish_reason,
                    "message": {
                        "reasoning_content": "".join(reasoning_parts),
                        "content": "".join(content_parts),
                        "tool_calls": ([{}] * tool_calls_count) if tool_calls_count else None,
                    },
                    "logprobs": {
                        "reasoning_content": rc_lps,
                        "content": ct_lps,
                    },
                }],
            }
            return True, status, elapsed, body, None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
        elapsed = round(time.perf_counter() - t0, 3)
        return False, e.code, elapsed, None, f"HTTP {e.code}: {raw[:500]}"
    except Exception as e:
        elapsed = round(time.perf_counter() - t0, 3)
        return False, None, elapsed, None, f"{type(e).__name__}: {e}"


def http_post_anthropic_sse(url: str, headers: dict, payload: dict, read_timeout: int = 300, max_wall_time: int = 1800):
    """Stream Anthropic-compatible SSE (MiniMax) and reassemble into normalized body dict."""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = dict(headers)
    hdrs["Accept"] = "text/event-stream"
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.perf_counter()
    thinking_parts = []
    text_parts = []
    other_blocks = []
    usage = {}
    stop_reason = None
    resp_model = None
    saw_stop = False
    try:
        with opener.open(req, timeout=read_timeout) as resp:
            status = resp.status
            cur_event = None
            data_lines = []
            for raw_line in resp:
                if (time.perf_counter() - t0) > max_wall_time:
                    elapsed = round(time.perf_counter() - t0, 3)
                    return False, 408, elapsed, None, f"Wall-clock timeout exceeded ({max_wall_time}s)"
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    if not data_lines:
                        cur_event = None
                        continue
                    payload_str = "\n".join(data_lines)
                    ev_name = cur_event
                    cur_event = None
                    data_lines = []
                    try:
                        obj = json.loads(payload_str)
                    except Exception:
                        continue
                    et = obj.get("type") or ev_name
                    if et == "error":
                        elapsed = round(time.perf_counter() - t0, 3)
                        return False, status, elapsed, None, f"Anthropic SSE error: {obj}"
                    elif et == "message_start":
                        msg = obj.get("message") or {}
                        resp_model = msg.get("model") or resp_model
                        if isinstance(msg.get("usage"), dict):
                            usage.update(msg["usage"])
                    elif et == "content_block_start":
                        cb = obj.get("content_block") or {}
                        bt = cb.get("type")
                        if bt not in ("thinking", "text", None):
                            other_blocks.append({"type": bt, "name": cb.get("name"), "keys": sorted(cb.keys())})
                    elif et == "content_block_delta":
                        delta = obj.get("delta") or {}
                        dt = delta.get("type")
                        if dt == "thinking_delta":
                            thinking_parts.append(delta.get("thinking") or "")
                        elif dt == "text_delta":
                            text_parts.append(delta.get("text") or "")
                    elif et == "message_delta":
                        delta = obj.get("delta") or {}
                        if delta.get("stop_reason"):
                            stop_reason = delta["stop_reason"]
                        if isinstance(obj.get("usage"), dict):
                            for k, v in obj["usage"].items():
                                if v is not None:
                                    usage[k] = v
                    elif et == "message_stop":
                        saw_stop = True
                        break
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    cur_event = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())

            elapsed = round(time.perf_counter() - t0, 3)
            if not stop_reason or not saw_stop:
                return (
                    False,
                    status,
                    elapsed,
                    None,
                    f"Incomplete Anthropic SSE stream (stop_reason={stop_reason!r}, saw_stop={saw_stop})",
                )
            content_blocks = []
            if thinking_parts:
                content_blocks.append({"type": "thinking", "thinking": "".join(thinking_parts)})
            if text_parts:
                content_blocks.append({"type": "text", "text": "".join(text_parts)})
            content_blocks.extend(other_blocks)
            body = {
                "model": resp_model,
                "stop_reason": stop_reason,
                "usage": usage,
                "content": content_blocks,
            }
            return True, status, elapsed, body, None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
        elapsed = round(time.perf_counter() - t0, 3)
        return False, e.code, elapsed, None, f"HTTP {e.code}: {raw[:500]}"
    except Exception as e:
        elapsed = round(time.perf_counter() - t0, 3)
        return False, None, elapsed, None, f"{type(e).__name__}: {e}"


def extract_anthropic_parts(body: dict):
    thinking_parts = []
    text_parts = []
    other_blocks = []
    for block in body.get("content", []) or []:
        if not isinstance(block, dict):
            other_blocks.append({"type": type(block).__name__, "preview": str(block)[:200]})
            continue
        btype = block.get("type")
        if btype == "thinking":
            thinking_parts.append(block.get("thinking", "") or "")
        elif btype == "text":
            text_parts.append(block.get("text", "") or "")
        else:
            other_blocks.append({
                "type": btype,
                "name": block.get("name"),
                "keys": sorted(block.keys()),
                "preview": str(block)[:240],
            })
    return "\n".join(thinking_parts), "\n".join(text_parts), other_blocks


def build_anthropic_payload(job: dict, profile: dict, stream: bool) -> dict:
    sys_block = {"type": "text", "text": job["system_prompt"], "cache_control": {"type": "ephemeral"}}
    user_block = {"type": "text", "text": job["user_prompt"]}
    if profile.get("dual_cache_control", True):
        user_block["cache_control"] = {"type": "ephemeral"}

    payload = {
        "model": profile["model"],
        "max_tokens": profile["max_tokens"],
        "system": [sys_block],
        "thinking": {"type": "adaptive"},
        "messages": [{"role": "user", "content": [user_block]}],
    }
    if profile.get("effort"):
        payload["output_config"] = {"effort": profile["effort"]}
    if stream:
        payload["stream"] = True
    return payload


def build_openai_payload(job: dict, profile: dict, stream: bool) -> dict:
    payload = {
        "model": profile["model"],
        "max_tokens": profile["max_tokens"],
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


def run_one_job(job: dict, api_key: str, profile: dict, cfg: dict) -> dict:
    enforce_policy_guards(profile)
    mkey = job["model_key"]
    task_id = job["task_id"]
    condition = job["condition"]
    rep = job["rep"]
    run_id = f"{mkey}__{task_id}__{condition}__r{rep}"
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

    for attempt in range(1, cfg["max_retries"] + 1):
        total_attempts = attempt
        if use_stream:
            if protocol == "anthropic":
                ok, status, elapsed, body, err = http_post_anthropic_sse(
                    profile["endpoint"], headers, payload,
                    read_timeout=cfg["stream_read_timeout"],
                    max_wall_time=cfg["timeout"],
                )
            else:
                ok, status, elapsed, body, err = http_post_openai_sse(
                    profile["endpoint"], headers, payload,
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
            if protocol == "anthropic":
                thinking_text, final_answer, other_blocks = extract_anthropic_parts(body)
                stop_reason = body.get("stop_reason")
                truncated = (stop_reason == "max_tokens")
                base_resp = body.get("base_resp") or {}
                if base_resp.get("status_code", 0) not in (0, None):
                    last_err = f"base_resp error: {base_resp}"
                elif (not truncated) and not final_answer.strip() and not thinking_text.strip() and not other_blocks:
                    last_err = "Empty thinking, final_answer, and blocks returned"
                else:
                    usage = body.get("usage") or {}
                    out_details = usage.get("output_tokens_details") or {}
                    thinking_tokens = out_details.get("thinking_tokens")
                    output_tokens = usage.get("output_tokens")
                    in_uncached = usage.get("input_tokens") or 0
                    cache_read = usage.get("cache_read_input_tokens") or 0
                    cache_create = usage.get("cache_creation_input_tokens") or 0
                    input_tokens_total = in_uncached + cache_read + cache_create
                    return {
                        "run_id": run_id,
                        "model_key": mkey,
                        "provider": profile["provider"],
                        "protocol": f"{protocol}{'-sse' if use_stream else ''}",
                        "stream": use_stream,
                        "endpoint": profile["endpoint"],
                        "model": body.get("model") or profile["model"],
                        "effort": profile.get("effort"),
                        "max_tokens": profile["max_tokens"],
                        "task_id": task_id,
                        "track": job["track"],
                        "condition": condition,
                        "prompt_lang": job["prompt_lang"],
                        "has_lang_rule": job["has_lang_rule"],
                        "rule_position": job["rule_position"],
                        "rep": rep,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "attempts": total_attempts,
                        "elapsed_s": elapsed,
                        "stop_reason": stop_reason,
                        "truncated": truncated,
                        "terminal": True,
                        "usage": usage,
                        "input_tokens_total": input_tokens_total,
                        "cache_creation_input_tokens": cache_create,
                        "cache_read_input_tokens": cache_read,
                        "output_tokens": output_tokens,
                        "thinking_tokens": thinking_tokens,
                        "answer_tokens_est": (
                            (output_tokens - thinking_tokens)
                            if (isinstance(output_tokens, int) and isinstance(thinking_tokens, int))
                            else None
                        ),
                        "thinking": thinking_text,
                        "final_answer": final_answer,
                        "other_blocks": other_blocks,
                        "thinking_chars": len(thinking_text),
                        "answer_chars": len(final_answer),
                        "ok": True,
                        "error": None,
                    }
            else:
                choices = body.get("choices") or []
                if not choices:
                    last_err = "Empty choices in OpenAI response"
                else:
                    c0 = choices[0]
                    msg = c0.get("message") or {}
                    thinking_text = msg.get("reasoning_content") or ""
                    final_answer = msg.get("content") or ""
                    other_blocks = []
                    if msg.get("tool_calls"):
                        other_blocks.append({"type": "tool_calls", "count": len(msg["tool_calls"])})
                    stop_reason = c0.get("finish_reason")
                    truncated = (stop_reason == "length")
                    if (not truncated) and not final_answer.strip() and not thinking_text.strip() and not other_blocks:
                        last_err = "Empty reasoning_content and content returned"
                    else:
                        usage = body.get("usage") or {}
                        pt_details = usage.get("prompt_tokens_details") or {}
                        ct_details = usage.get("completion_tokens_details") or {}
                        in_tot = usage.get("prompt_tokens") or 0
                        cache_read = usage.get("prompt_cache_hit_tokens")
                        if cache_read is None:
                            cache_read = pt_details.get("cached_tokens") or 0
                        cache_miss = usage.get("prompt_cache_miss_tokens")
                        cache_create = cache_miss if isinstance(cache_miss, int) else max(0, in_tot - cache_read)
                        output_tokens = usage.get("completion_tokens")
                        thinking_tokens = ct_details.get("reasoning_tokens")

                        lp_obj = c0.get("logprobs") if isinstance(c0.get("logprobs"), dict) else {}
                        rc_lps = lp_obj.get("reasoning_content") or []
                        ct_lps = lp_obj.get("content") or []
                        head_reasoning_lp = extract_head_logprobs(rc_lps, 5)
                        head_content_lp = extract_head_logprobs(ct_lps, 3)
                        lp_summary = summarize_deepseek_logprobs(rc_lps, ct_lps) if (rc_lps or ct_lps) else None

                        return {
                            "run_id": run_id,
                            "model_key": mkey,
                            "provider": profile["provider"],
                            "protocol": f"{protocol}{'-sse' if use_stream else ''}",
                            "stream": use_stream,
                            "endpoint": profile["endpoint"],
                            "model": body.get("model") or profile["model"],
                            "effort": profile.get("effort"),
                            "max_tokens": profile["max_tokens"],
                            "task_id": task_id,
                            "track": job["track"],
                            "condition": condition,
                            "prompt_lang": job["prompt_lang"],
                            "has_lang_rule": job["has_lang_rule"],
                            "rule_position": job["rule_position"],
                            "rep": rep,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "attempts": total_attempts,
                            "elapsed_s": elapsed,
                            "stop_reason": stop_reason,
                            "truncated": truncated,
                            "terminal": True,
                            "usage": usage,
                            "input_tokens_total": in_tot,
                            "cache_creation_input_tokens": cache_create,
                            "cache_read_input_tokens": cache_read,
                            "output_tokens": output_tokens,
                            "thinking_tokens": thinking_tokens,
                            "answer_tokens_est": (
                                (output_tokens - thinking_tokens)
                                if (isinstance(output_tokens, int) and isinstance(thinking_tokens, int))
                                else None
                            ),
                            "first_reasoning_logprobs": head_reasoning_lp,
                            "first_content_logprobs": head_content_lp,
                            "reasoning_logprobs_summary": lp_summary,
                            "thinking": thinking_text,
                            "final_answer": final_answer,
                            "other_blocks": other_blocks,
                            "thinking_chars": len(thinking_text),
                            "answer_chars": len(final_answer),
                            "ok": True,
                            "error": None,
                        }
        else:
            last_err = err
            err_l = str(last_err).lower()
            is_timeout_err = (
                status in (408, 504)
                or "timed out" in err_l
                or "timeout" in err_l
            )

        if is_timeout_err:
            if timeout_retries_used >= cfg["timeout_max_retries"] or attempt == cfg["max_retries"]:
                break
            timeout_retries_used += 1
        else:
            retryable = (
                (status is None)
                or (status in (429, 500, 502, 503))
                or ("Empty" in str(last_err))
                or ("Incomplete" in str(last_err))
            )
            if not retryable or attempt == cfg["max_retries"]:
                break
        backoff = min(30.0, (2.0 ** attempt) + random.uniform(0.3, 1.5))
        time.sleep(backoff)

    return {
        "run_id": run_id,
        "model_key": mkey,
        "provider": profile["provider"],
        "protocol": f"{protocol}{'-sse' if use_stream else ''}",
        "stream": use_stream,
        "endpoint": profile["endpoint"],
        "model": profile["model"],
        "effort": profile.get("effort"),
        "max_tokens": profile["max_tokens"],
        "task_id": task_id,
        "track": job["track"],
        "condition": condition,
        "prompt_lang": job["prompt_lang"],
        "has_lang_rule": job["has_lang_rule"],
        "rule_position": job["rule_position"],
        "rep": rep,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "attempts": total_attempts,
        "elapsed_s": None,
        "stop_reason": "timeout_terminal" if is_timeout_err else None,
        "truncated": bool(is_timeout_err),
        "terminal": bool(is_timeout_err),
        "usage": None,
        "input_tokens_total": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": None,
        "thinking_tokens": None,
        "answer_tokens_est": None,
        "thinking": "",
        "final_answer": "",
        "other_blocks": [],
        "thinking_chars": 0,
        "answer_chars": 0,
        "ok": False,
        "error": f"status={last_status} err={last_err}",
    }


def sort_tasks_for_warmup(tasks_list: list) -> list:
    prio = {tid: i for i, tid in enumerate(WARMUP_TASK_PRIORITY)}
    return sorted(tasks_list, key=lambda t: (prio.get(t["id"], 999), t["id"]))


def chain_batches_by_system_prompt(batches: list) -> list:
    """Group batches with byte-identical system_prompt adjacently to maximize Prompt Cache reuse."""
    groups = []
    seen = {}
    for b in batches:
        sp = b["task_queues"][0][1][0]["system_prompt"]
        if sp in seen:
            groups[seen[sp]].append(b)
        else:
            seen[sp] = len(groups)
            groups.append([b])
    chained = []
    for g in groups:
        chained.extend(g)
    return chained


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
    cond_batches: list,
    api_key: str,
    workers: int,
    cfg: dict,
    record_cb,
):
    """
    Cache-keepalive event-driven concurrent scheduler per provider lane:
      1. Warm-up fastest task's r1 synchronously unless previous batch warmed the identical system prompt within 180s.
      2. Event-driven pool (`hit_q` priority for r2..rN inside TTL; `warm_q` for remaining tasks' r1).
      3. Quota/billing circuit breaker (halts this provider lane cleanly without killing the peer lane).
    """
    last_sys_text = None
    last_sys_ts = 0.0
    consec_fail = 0
    halted = False

    def check_halt(rec: dict) -> bool:
        nonlocal consec_fail, halted
        if rec.get("ok"):
            consec_fail = 0
            return False
        err_s = str(rec.get("error") or "")
        consec_fail += 1
        if is_quota_or_billing_error(err_s) or consec_fail >= 3:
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

        batch_workers = min(workers, int(profile.get("default_workers") or workers))
        sys_text = task_queues[0][1][0]["system_prompt"]
        sys_already_hot = (sys_text == last_sys_text) and ((time.perf_counter() - last_sys_ts) < 180.0)

        hit_q = deque()
        warm_q = deque()

        if not sys_already_hot:
            _, t0_jobs = task_queues[0]
            rec0 = run_one_job(t0_jobs[0], api_key, profile, cfg)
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
            in_flight = {}

            def fill_slots():
                while len(in_flight) < batch_workers and not halted:
                    if hit_q:
                        job, tag = hit_q.popleft()
                        fut = ex.submit(run_one_job, job, api_key, profile, cfg)
                        in_flight[fut] = (tag, [])
                    elif warm_q:
                        _, first_j, rest_j = warm_q.popleft()
                        fut = ex.submit(run_one_job, first_j, api_key, profile, cfg)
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


def main():
    parser = argparse.ArgumentParser(description="Phase-3 streaming cache-keepalive benchmark runner with white-box logprobs")
    parser.add_argument("--tasks", default=DEFAULT_TASKS_PATH)
    parser.add_argument("--prompts", default=DEFAULT_PROMPTS_PATH)
    parser.add_argument("--output", default="", help="Output JSONL path (auto-routes by --stage2-probe vs formal)")
    parser.add_argument("--stage2-probe", action="store_true", help="Run Stage-2 calibration probe (isolated output, excludes f3_zh_holdout)")
    parser.add_argument("--include-holdout", action="store_true", help="Explicitly allow f3_zh_holdout in formal confirmation runs")
    parser.add_argument("--models", default="", help="Comma-separated model profile keys (overrides preset)")
    parser.add_argument("--conditions", default="", help="Comma-separated condition names (overrides preset)")
    parser.add_argument("--task-ids", default="", help="Optional comma-separated subset of task IDs")
    parser.add_argument("--reps", type=int, default=0, help="Override repetitions per cell (default: 1 for probe, 3 for custom/formal)")
    parser.add_argument("--minimax-workers", type=int, default=4, help="Max concurrent workers for MiniMax lane")
    parser.add_argument("--deepseek-workers", type=int, default=6, help="Max concurrent workers for DeepSeek lane")
    parser.add_argument("--max-tokens", type=int, default=0, help="Override profile max_tokens if > 0 (capped at 196608)")
    parser.add_argument("--effort", default="", help="Optional global effort override")
    parser.add_argument("--no-stream", action="store_true", help="Disable SSE streaming (not recommended for 128K-192K runs)")
    parser.add_argument("--stream-read-timeout", type=int, default=300, help="Per-chunk socket read timeout seconds in SSE mode")
    parser.add_argument("--max-retries", type=int, default=4)
    parser.add_argument("--timeout-max-retries", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=1800, help="Total wall-clock timeout seconds per call (default 1800s)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    # Strict probe vs formal physical output isolation
    if args.stage2_probe:
        if args.include_holdout:
            raise ValueError("Policy violation (SPEC Sec 3.5): --stage2-probe MUST NEVER include f3_zh_holdout!")
        if not args.output:
            args.output = DEFAULT_PROBE_OUTPUT_PATH
        if os.path.basename(args.output).lower() in ("formal_runs.jsonl", "raw_runs.jsonl"):
            raise ValueError("Policy violation: --stage2-probe MUST NOT write to formal_runs.jsonl or raw_runs.jsonl!")
    else:
        if not args.output:
            args.output = DEFAULT_FORMAL_OUTPUT_PATH

    all_tasks, used_mock = load_tasks(args.tasks, allow_mock_if_missing=args.dry_run)
    all_tasks = sort_tasks_for_warmup(all_tasks)
    if args.stage2_probe:
        before_n = len(all_tasks)
        all_tasks = [t for t in all_tasks if t["id"] not in HELDOUT_TASK_IDS]
        if len(all_tasks) < before_n:
            print(f"[guard] Stage-2 probe excluded held-out tasks: {sorted(HELDOUT_TASK_IDS)}", flush=True)
    elif not args.include_holdout and not args.task_ids:
        # Require explicit --include-holdout or explicit --task-ids to touch f3_zh_holdout
        before_n = len(all_tasks)
        all_tasks = [t for t in all_tasks if t["id"] not in HELDOUT_TASK_IDS]
        if len(all_tasks) < before_n:
            print("[guard] Excluding f3_zh_holdout by default (pass --include-holdout for final confirmation)", flush=True)

    tasks_by_id = {t["id"]: t for t in all_tasks}
    conditions = load_prompts(args.prompts)
    done_keys = load_completed_keys(args.output)

    # Build spec list
    t_filter = [t.strip() for t in args.task_ids.split(",") if t.strip()] or None
    if t_filter and args.stage2_probe and (set(t_filter) & HELDOUT_TASK_IDS):
        raise ValueError("Policy violation: cannot select held-out task under --stage2-probe!")

    if args.stage2_probe and not args.models and not args.conditions:
        spec_list = [
            {
                "model_key": item["model_key"],
                "condition": item["condition"],
                "task_ids": t_filter if t_filter is not None else item["task_ids"],
                "reps": args.reps if args.reps > 0 else item["reps"],
            }
            for item in STAGE2_PROBE_SPEC
        ]
    else:
        model_keys = [m.strip() for m in (args.models or "deepseek-flash-high,minimax-m4-xhigh").split(",") if m.strip()]
        cond_names = [c.strip() for c in (args.conditions or "C3_SOTA_Falsify,C4_SOTA_HybridUser,C0_EN_Base").split(",") if c.strip()]
        reps = args.reps if args.reps > 0 else (1 if args.stage2_probe else 3)
        spec_list = [
            {"model_key": mk, "condition": cn, "task_ids": t_filter, "reps": reps}
            for mk in model_keys
            for cn in cond_names
        ]

    provider_batches = defaultdict(list)
    total_expected = 0
    total_pending = 0

    for item in spec_list:
        mk = item["model_key"]
        cn = item["condition"]
        if mk not in MODEL_PROFILES:
            raise ValueError(f"Unknown model key '{mk}'. Allowed: {sorted(MODEL_PROFILES.keys())}")
        if cn not in conditions:
            raise ValueError(f"Unknown condition '{cn}'. Available: {sorted(conditions.keys())}")
        profile = dict(MODEL_PROFILES[mk])
        if args.max_tokens > 0:
            profile["max_tokens"] = args.max_tokens
        if args.effort:
            profile["effort"] = args.effort
        enforce_policy_guards(profile)

        cinfo = conditions[cn]
        if item["task_ids"] is None:
            selected_tasks = all_tasks
        else:
            missing = [tid for tid in item["task_ids"] if tid not in tasks_by_id]
            if missing:
                raise ValueError(f"Requested task_ids not available: {missing}")
            selected_tasks = sort_tasks_for_warmup([tasks_by_id[tid] for tid in item["task_ids"]])

        reps = item["reps"]
        task_queues = []
        for t in selected_tasks:
            total_expected += reps
            user_text = t["prompt"] + (cinfo.get("user_suffix") or "")
            jlist = []
            for rep in range(1, reps + 1):
                if (mk, t["id"], cn, rep) in done_keys:
                    continue
                jlist.append({
                    "model_key": mk,
                    "task_id": t["id"],
                    "track": t.get("track", "unknown"),
                    "condition": cn,
                    "prompt_lang": cinfo["prompt_lang"],
                    "has_lang_rule": cinfo["has_lang_rule"],
                    "rule_position": cinfo["rule_position"],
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

    # Reorder batches per provider lane so identical system prompts always chain back-to-back
    for prov in list(provider_batches.keys()):
        provider_batches[prov] = chain_batches_by_system_prompt(provider_batches[prov])

    mode_str = "STAGE2-PROBE" if args.stage2_probe else ("FORMAL+HOLDOUT" if args.include_holdout else "CUSTOM/FORMAL")
    print(
        f"[plan] mode={mode_str} stream={not args.no_stream} mock_tasks={used_mock} "
        f"output={args.output} expected={total_expected} already_done={len(done_keys)} pending={total_pending} "
        f"providers={list(provider_batches.keys())} workers=(mm:{args.minimax_workers}, ds:{args.deepseek_workers}) "
        f"timeout={args.timeout}s read_timeout={args.stream_read_timeout}s",
        flush=True,
    )

    if args.dry_run:
        for prov, batches in provider_batches.items():
            w = args.minimax_workers if prov == "minimax-cn" else args.deepseek_workers
            p_total = sum(len(jl) for b in batches for _, jl in b["task_queues"])
            print(f"\n  === Provider Lane: {prov} (max_workers={w}, pending={p_total}) ===", flush=True)
            prev_sys = None
            for b in batches:
                sys_s = b["task_queues"][0][1][0]["system_prompt"]
                reuses = (sys_s == prev_sys)
                prev_sys = sys_s
                b_cnt = sum(len(jl) for _, jl in b["task_queues"])
                t_summary = ", ".join(f"{tid}(r{jl[0]['rep']}..r{jl[-1]['rep']})" for tid, jl in b["task_queues"])
                prof = b["profile"]
                print(
                    f"    batch: {b['model_key']:19s} | {b['condition']:18s} | eff={prof['effort']:5s} | "
                    f"max_tok={prof['max_tokens']:6d} | lp={str(prof['capture_logprobs']):5s} | n={b_cnt:2d} | "
                    f"sys_chain={'REUSE_HOT' if reuses else 'WARM_FIRST'} | tasks=[{t_summary}]",
                    flush=True,
                )
        return

    if total_pending == 0:
        print("[done] All jobs already completed!", flush=True)
        return

    keys_by_provider = {}
    for prov in provider_batches.keys():
        if prov == "minimax-cn":
            k = load_minimax_key()
            if not k:
                print("[fatal] MINIMAX_CN_API_KEY not found", file=sys.stderr)
                sys.exit(2)
            keys_by_provider[prov] = k
        elif prov == "deepseek":
            k = load_deepseek_key()
            if not k:
                print("[fatal] DEEPSEEK_API_KEY not found", file=sys.stderr)
                sys.exit(2)
            keys_by_provider[prov] = k

    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    write_lock = threading.Lock()
    cfg = {
        "stream": not args.no_stream,
        "stream_read_timeout": args.stream_read_timeout,
        "max_retries": args.max_retries,
        "timeout_max_retries": args.timeout_max_retries,
        "timeout": args.timeout,
    }

    counters = {"completed": 0, "succeeded": 0, "failed": 0}
    stats_by_model = defaultdict(lambda: {
        "ok": 0, "fail": 0, "trunc": 0,
        "in_tot": 0, "cache_create": 0, "cache_read": 0,
        "think_tok": 0, "out_tok": 0,
    })
    t_start = time.perf_counter()

    def record_result(rec: dict, phase_tag: str):
        with write_lock:
            counters["completed"] += 1
            comp = counters["completed"]
            st = stats_by_model[rec["model_key"]]
            if rec["ok"]:
                counters["succeeded"] += 1
                st["ok"] += 1
                if rec.get("truncated"):
                    st["trunc"] += 1
                st["in_tot"] += rec.get("input_tokens_total") or 0
                st["cache_create"] += rec.get("cache_creation_input_tokens") or 0
                st["cache_read"] += rec.get("cache_read_input_tokens") or 0
                st["think_tok"] += rec.get("thinking_tokens") or 0
                st["out_tok"] += rec.get("output_tokens") or 0
            else:
                counters["failed"] += 1
                st["fail"] += 1

            with open(args.output, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()

            in_tot = rec.get("input_tokens_total") or 0
            c_read = rec.get("cache_read_input_tokens") or 0
            c_rate = f"{(c_read / in_tot * 100):.1f}%" if in_tot > 0 else "n/a"
            zh_r = quick_zh_ratio(rec.get("thinking") or "")
            lp_ov = (rec.get("reasoning_logprobs_summary") or {}).get("reasoning_overall") or {}
            pzh_s = f" pzh={lp_ov.get('mean_p_zh_top5')}" if lp_ov.get("mean_p_zh_top5") is not None else ""
            status_tag = "OK" if rec["ok"] else ("TERM_FAIL" if rec.get("terminal") else "FAIL")
            trunc_tag = " [TRUNC]" if rec.get("truncated") else ""
            print(
                f"[{comp:3d}/{total_pending}] {status_tag}{trunc_tag} ({phase_tag}) "
                f"{rec['model_key']:19s} | {rec['task_id']:13s} | {rec['condition']:18s} | r{rec['rep']} | "
                f"in={in_tot} rd={c_read}({c_rate}) th={rec['thinking_tokens']} out={rec['output_tokens']} "
                f"zh={zh_r}{pzh_s} t={rec['elapsed_s']}s"
                + (f" err={rec['error']}" if not rec["ok"] else ""),
                flush=True,
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(provider_batches)) as lane_ex:
        lane_futs = {}
        for prov, batches in provider_batches.items():
            w = args.minimax_workers if prov == "minimax-cn" else args.deepseek_workers
            fut = lane_ex.submit(
                run_provider_lane, prov, batches, keys_by_provider[prov], w, cfg, record_result
            )
            lane_futs[fut] = prov
        for fut in concurrent.futures.as_completed(lane_futs):
            fut.result()

    total_s = round(time.perf_counter() - t_start, 2)
    print(
        f"\n[summary] finished={counters['completed']} succeeded={counters['succeeded']} "
        f"failed={counters['failed']} wall_time={total_s}s output={args.output}",
        flush=True,
    )
    for mk, st in sorted(stats_by_model.items()):
        hr = (st["cache_read"] / st["in_tot"] * 100.0) if st["in_tot"] > 0 else 0.0
        print(
            f"  [{mk}] ok={st['ok']} fail={st['fail']} trunc={st['trunc']} | "
            f"in_tot={st['in_tot']} cache_create={st['cache_create']} cache_read={st['cache_read']} "
            f"(hit_rate={hr:.1f}%) | think_tok={st['think_tok']} out_tok={st['out_tok']}",
            flush=True,
        )
    if counters["failed"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
