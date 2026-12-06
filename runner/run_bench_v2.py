#!/usr/bin/env python3
"""
Phase-2 Dual-Model Cache-Keepalive Concurrent Benchmark Runner (MiniMax-M4 vs DeepSeek non-Pro).

Core engineering guarantees (updated per Stage-1 Audit #40 & Coordinator Triage #41/#56):
1. Anti-Truncation Budget: Default max_tokens=65536 across all profiles (both models support >=131k;
   zero extra cost for runs finishing below 32k, eliminates tail truncation & artificial floors).
2. Dual-Provider Parallel + Cache-Keepalive Event-Driven Scheduler:
   - MiniMax-M4 and DeepSeek-Flash execute in parallel provider lanes (zero cross-provider blocking,
     atomic append via shared write_lock).
   - Within each provider, conditions are ordered to chain byte-identical system prompts
     (ZH-SysRule -> ZH-Prime; ZH-Context -> ZH-UserRule) to reuse system cache across conditions.
   - Within each (model, condition) batch:
     (a) Warm-up: runs fastest task's first pending rep (r1) synchronously to populate system cache
         (and that task's user-prompt cache breakpoint).
     (b) Keepalive concurrent wave (MiniMax 4 workers, DeepSeek 6 workers): immediately bursts the
         warmed task's r2..rN AND remaining tasks' r1 concurrently so the 5-min TTL never expires.
     (c) Event-driven chaining: as soon as any task's r1 finishes, its r2..rN are immediately
         dispatched at priority inside the TTL window to maximize dual-breakpoint (system+user) hits.
3. Strict Pilot Isolation (Audit 3.1): --pilot auto-routes to pilot_runs.jsonl and forbids raw_runs.jsonl.
4. Timeout & Retry Hygiene (Audit 3.2): timeout>=1200s, timeout retries capped at 1, terminal failure/
   truncation recorded as final (never resampled on resume -> zero survivorship bias / double billing).
5. Safety & Policy Guards: Zero secret printing; hard forbid on any DeepSeek Pro model; hard forbid
   on cross-model fabricated ZH-Prime history.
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

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_TASKS_PATH = str(REPO_ROOT / "benchmarks" / "v2" / "tasks_v2.json")
DEFAULT_PROMPTS_PATH = str(REPO_ROOT / "prompts" / "prompts_v2.json")
DEFAULT_OUTPUT_PATH = str(REPO_ROOT / "results" / "v2" / "raw_runs.jsonl")
DEFAULT_PILOT_OUTPUT_PATH = str(REPO_ROOT / "results" / "v2" / "pilot_runs.jsonl")
DEFAULT_PRIME_MINIMAX_PATH = str(REPO_ROOT / "prompts" / "prime_anchor_minimax_zh_strong.json")

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
EN_ALPHA_RE = re.compile(r"[A-Za-z]")

# Faster tasks first for initial condition system-cache warm-up (avoids >300s cold warm-up)
WARMUP_TASK_PRIORITY = ["hard_logic_1", "hard_logic_2", "hard_zh_1", "hard_code_1"]

# Registry of allowed non-Pro model profiles (default max_tokens=65536 per #56)
MODEL_PROFILES = {
    "minimax-m4": {
        "provider": "minimax-cn",
        "protocol": "anthropic",
        "endpoint": "https://api.minimax.cn/anthropic/v1/messages",
        "model": "MiniMax-M4",
        "effort": "high",
        "max_tokens": 65536,
        "dual_cache_control": True,
        "default_workers": 4,
    },
    "minimax-m4-xhigh": {
        "provider": "minimax-cn",
        "protocol": "anthropic",
        "endpoint": "https://api.minimax.cn/anthropic/v1/messages",
        "model": "MiniMax-M4",
        "effort": "xhigh",
        "max_tokens": 65536,
        "dual_cache_control": True,
        "default_workers": 4,
    },
    "deepseek-flash": {
        "provider": "deepseek",
        "protocol": "openai",
        "endpoint": "https://api.deepseek.com/v1/chat/completions",
        "model": "deepseek-flash",
        "effort": "high",
        "max_tokens": 65536,
        "dual_cache_control": False,
        "capture_logprobs": True,
        "default_workers": 6,
    },
    "deepseek-flash-anth": {
        "provider": "deepseek",
        "protocol": "anthropic",
        "endpoint": "https://api.deepseek.com/anthropic/v1/messages",
        "model": "deepseek-flash",
        "effort": "high",
        "max_tokens": 65536,
        "dual_cache_control": True,
        "default_workers": 6,
    },
}

# Formal Phase-2 109-call exact matrix (#56), ordered to chain identical system prompts!
FORMAL_V2_SPEC = [
    # MiniMax-M4: 36 main + 9 ZH-Prime = 45 calls
    # (ZH-SysRule -> ZH-Prime share byte-identical system prompt!)
    {"model_key": "minimax-m4", "condition": "ZH-SysRule", "task_ids": None, "reps": 3},
    {"model_key": "minimax-m4", "condition": "ZH-Prime", "task_ids": ["hard_logic_1", "hard_logic_2", "hard_code_1"], "reps": 3},
    {"model_key": "minimax-m4", "condition": "EN-Sys", "task_ids": None, "reps": 3},
    {"model_key": "minimax-m4", "condition": "ZH-UserRule", "task_ids": None, "reps": 3},
    # DeepSeek-Flash: 4 conditions x 4 tasks x 4 reps = 64 calls
    # (ZH-Context -> ZH-UserRule share byte-identical system prompt!)
    {"model_key": "deepseek-flash", "condition": "ZH-SysRule", "task_ids": None, "reps": 4},
    {"model_key": "deepseek-flash", "condition": "ZH-Context", "task_ids": None, "reps": 4},
    {"model_key": "deepseek-flash", "condition": "ZH-UserRule", "task_ids": None, "reps": 4},
    {"model_key": "deepseek-flash", "condition": "EN-Sys", "task_ids": None, "reps": 4},
]


def load_minimax_key() -> str:
    return (os.environ.get("MINIMAX_API_KEY") or os.environ.get("MINIMAX_CN_API_KEY") or "").strip()


def load_deepseek_key() -> str:
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def enforce_no_pro_guard(profile: dict):
    if profile["provider"] == "deepseek" and "pro" in profile["model"].lower():
        raise ValueError(f"Policy violation: DeepSeek Pro models are forbidden ({profile['model']})")


def load_tasks(path: str) -> list:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        return data["tasks"]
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
    H2 + Stage-1 Audit 3.2 fix:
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


def http_post_json(url: str, headers: dict, payload: dict, timeout: int = 1200):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            elapsed = round(time.perf_counter() - t0, 3)
            body = json.loads(raw)
            return True, resp.status, elapsed, body, None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
        elapsed = round(time.perf_counter() - t0, 3)
        return False, e.code, elapsed, None, f"HTTP {e.code}: {raw[:400]}"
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


def build_anthropic_payload(job: dict, profile: dict, prime_anchor: dict = None) -> dict:
    sys_block = {"type": "text", "text": job["system_prompt"], "cache_control": {"type": "ephemeral"}}
    user_block = {"type": "text", "text": job["user_prompt"]}
    if profile.get("dual_cache_control", True):
        user_block["cache_control"] = {"type": "ephemeral"}

    messages = []
    if job.get("uses_prime_turn") and prime_anchor:
        messages.append({"role": "user", "content": prime_anchor["warmup_prompt"]})
        messages.append({"role": "assistant", "content": prime_anchor["assistant_content_with_thinking"]})
    messages.append({"role": "user", "content": [user_block]})

    payload = {
        "model": profile["model"],
        "max_tokens": profile["max_tokens"],
        "system": [sys_block],
        "thinking": {"type": "adaptive"},
        "messages": messages,
    }
    if profile.get("effort"):
        payload["output_config"] = {"effort": profile["effort"]}
    return payload


def build_openai_payload(job: dict, profile: dict, prime_anchor: dict = None) -> dict:
    messages = [{"role": "system", "content": job["system_prompt"]}]
    if job.get("uses_prime_turn") and prime_anchor:
        messages.append({"role": "user", "content": prime_anchor["warmup_prompt"]})
        asst_text = "\n".join(
            b.get("text", "") for b in prime_anchor.get("assistant_content_text_only", []) if b.get("type") == "text"
        )
        messages.append({"role": "assistant", "content": asst_text})
    messages.append({"role": "user", "content": job["user_prompt"]})

    payload = {
        "model": profile["model"],
        "max_tokens": profile["max_tokens"],
        "messages": messages,
    }
    if profile.get("effort"):
        payload["reasoning_effort"] = profile["effort"]
    if profile.get("capture_logprobs"):
        payload["logprobs"] = True
        payload["top_logprobs"] = 5
    return payload


def extract_head_logprobs(lp_list, k: int = 3):
    if not isinstance(lp_list, list) or not lp_list:
        return None
    out = []
    for item in lp_list[:k]:
        lp = item.get("logprob")
        tops = []
        for t in (item.get("top_logprobs") or [])[:5]:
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


def run_one_job(job: dict, api_key: str, profile: dict, cfg: dict, prime_anchor: dict = None) -> dict:
    enforce_no_pro_guard(profile)
    mkey = job["model_key"]
    task_id = job["task_id"]
    condition = job["condition"]
    rep = job["rep"]
    run_id = f"{mkey}__{task_id}__{condition}__r{rep}"
    protocol = profile["protocol"]

    if job.get("uses_prime_turn"):
        if not prime_anchor:
            raise ValueError(f"ZH-Prime requires a native prime_anchor for {profile['model']}")
        anchor_model = prime_anchor.get("model")
        if anchor_model != profile["model"]:
            raise ValueError(
                f"Cross-model prime injection forbidden: anchor is '{anchor_model}' but target is '{profile['model']}'"
            )

    if protocol == "anthropic":
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
        payload = build_anthropic_payload(job, profile, prime_anchor)
    else:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        payload = build_openai_payload(job, profile, prime_anchor)

    last_err = None
    last_status = None
    total_attempts = 0
    timeout_retries_used = 0
    is_timeout_err = False
    for attempt in range(1, cfg["max_retries"] + 1):
        total_attempts = attempt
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
                        "protocol": protocol,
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
                        "uses_prime_turn": job["uses_prime_turn"],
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
                        head_reasoning_lp = extract_head_logprobs(lp_obj.get("reasoning_content"), 3)
                        head_content_lp = extract_head_logprobs(lp_obj.get("content"), 2)
                        return {
                            "run_id": run_id,
                            "model_key": mkey,
                            "provider": profile["provider"],
                            "protocol": protocol,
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
                            "uses_prime_turn": job["uses_prime_turn"],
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
            retryable = (status is None) or (status in (429, 500, 502, 503)) or ("Empty" in str(last_err))
            if not retryable or attempt == cfg["max_retries"]:
                break
        backoff = min(30.0, (2.0 ** attempt) + random.uniform(0.3, 1.5))
        time.sleep(backoff)

    return {
        "run_id": run_id,
        "model_key": mkey,
        "provider": profile["provider"],
        "protocol": protocol,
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
        "uses_prime_turn": job["uses_prime_turn"],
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
    prime_anchor: dict,
    record_cb,
):
    """
    Execute all (model_key, condition) batches for a single provider sequentially by condition,
    with event-driven cache-keepalive concurrency inside each condition and quota circuit breaker:
      1. Warm-up: synchronously run fastest task's first pending rep (r1) to write system + user cache.
      2. Concurrent keepalive pool (size=`workers`):
         - Priority queue `hit_q`: r2..rN of any task whose r1 just finished (maximizes dual-breakpoint hits!).
         - Secondary queue `warm_q`: r1 of remaining tasks in the same condition (hits system cache & warms user cache).
         - Whenever a slot opens, prefer `hit_q` (immediate TTL reuse!), else pop `warm_q`.
         - As soon as any `warm_q` r1 finishes, push its task's remaining r2..rN onto `hit_q`.
      3. Circuit breaker: halts this provider lane immediately on any billing/quota error or 3 consecutive
         non-OK failures (other provider lane keeps running unaffected).
    """
    last_sys_hash = None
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
        mkey = batch["model_key"]
        cond = batch["condition"]
        profile = batch["profile"]
        task_queues = batch["task_queues"]  # list of (task_id, [job_r1, job_r2, ...])
        if not task_queues:
            continue

        sys_text = task_queues[0][1][0]["system_prompt"]
        # Check if previous batch on same provider already warmed byte-identical system prompt within 180s
        sys_already_hot = (sys_text == last_sys_hash) and ((time.perf_counter() - last_sys_ts) < 180.0)

        hit_q = deque()   # (job, "HIT ")
        warm_q = deque()  # (task_id, first_job, rest_jobs)

        if not sys_already_hot:
            # Step 1: Synchronously run first task's first pending job to warm system (+ task0 user) cache
            t0_id, t0_jobs = task_queues[0]
            rec0 = run_one_job(t0_jobs[0], api_key, profile, cfg, prime_anchor)
            record_cb(rec0, "SYSW")
            if check_halt(rec0):
                break
            last_sys_hash = sys_text
            last_sys_ts = time.perf_counter()

            # Immediately queue t0's remaining reps at highest priority
            for rj in t0_jobs[1:]:
                hit_q.append((rj, "HIT "))
            # Queue remaining tasks' r1 for parallel system-hit + user-warmup
            for tid, jlist in task_queues[1:]:
                warm_q.append((tid, jlist[0], jlist[1:]))
        else:
            # System cache already warm from immediately preceding identical-system condition!
            # Launch r1 of each task concurrently; each r1 triggers its own r2..rN on completion.
            for tid, jlist in task_queues:
                warm_q.append((tid, jlist[0], jlist[1:]))

        if not hit_q and not warm_q:
            continue

        # Step 2: Event-driven keepalive concurrent execution
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            in_flight = {}  # future -> (phase_tag, followup_jobs)

            def fill_slots():
                while len(in_flight) < workers and not halted:
                    if hit_q:
                        job, tag = hit_q.popleft()
                        fut = ex.submit(run_one_job, job, api_key, profile, cfg, prime_anchor)
                        in_flight[fut] = (tag, [])
                    elif warm_q:
                        _, first_j, rest_j = warm_q.popleft()
                        fut = ex.submit(run_one_job, first_j, api_key, profile, cfg, prime_anchor)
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
                    last_sys_hash = sys_text
                    last_sys_ts = time.perf_counter()
                    # Immediately enqueue follow-up r2..rN at front of hit_q (inside TTL!)
                    for fj in reversed(followups):
                        hit_q.appendleft((fj, "HIT "))
                if not halted:
                    fill_slots()


def main():
    parser = argparse.ArgumentParser(description="Phase-2 dual-provider cache-keepalive benchmark runner")
    parser.add_argument("--tasks", default=DEFAULT_TASKS_PATH)
    parser.add_argument("--prompts", default=DEFAULT_PROMPTS_PATH)
    parser.add_argument("--output", default="", help="Output JSONL path (auto-routes to pilot_runs.jsonl under --pilot)")
    parser.add_argument("--formal-v2", action="store_true", help="Run the exact 109-call Phase-2 formal matrix (#56)")
    parser.add_argument("--models", default="minimax-m4,deepseek-flash", help="Comma-separated model profile keys")
    parser.add_argument("--conditions", default="EN-Sys,ZH-SysRule,ZH-UserRule", help="Comma-separated condition names")
    parser.add_argument("--task-ids", default="", help="Optional comma-separated subset of task IDs")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--minimax-workers", type=int, default=4, help="Concurrent workers for MiniMax lane")
    parser.add_argument("--deepseek-workers", type=int, default=6, help="Concurrent workers for DeepSeek lane")
    parser.add_argument("--max-tokens", type=int, default=0, help="Override profile max_tokens if > 0 (default profile=65536)")
    parser.add_argument("--effort", default="", help="Optional global effort override")
    parser.add_argument("--max-retries", type=int, default=4)
    parser.add_argument("--timeout-max-retries", type=int, default=1, help="Max retries on timeout errors (Audit 3.2)")
    parser.add_argument("--timeout", type=int, default=1200, help="HTTP timeout seconds (>=1200s per Audit 3.2)")
    parser.add_argument("--prime-anchor", default=DEFAULT_PRIME_MINIMAX_PATH)
    parser.add_argument("--pilot", action="store_true", help="Calibration pilot mode (isolated into pilot_runs.jsonl)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    # Stage-1 Audit 3.1: Strict physical isolation between pilot and formal raw_runs.jsonl
    if args.pilot:
        if not args.output:
            args.output = DEFAULT_PILOT_OUTPUT_PATH
        if os.path.basename(args.output).lower() == "raw_runs.jsonl":
            raise ValueError("Policy violation (Audit 3.1): --pilot MUST NOT write to raw_runs.jsonl!")
    else:
        if not args.output:
            args.output = DEFAULT_OUTPUT_PATH

    if args.timeout < 600:
        print(f"[warn] timeout={args.timeout}s is below recommended 1200s for 64k runs", file=sys.stderr)

    all_tasks = sort_tasks_for_warmup(load_tasks(args.tasks))
    tasks_by_id = {t["id"]: t for t in all_tasks}
    conditions = load_prompts(args.prompts)
    done_keys = load_completed_keys(args.output)

    # Build spec list
    if args.formal_v2:
        if args.pilot:
            raise ValueError("Do not combine --formal-v2 with --pilot")
        spec_list = FORMAL_V2_SPEC
    else:
        model_keys = [m.strip() for m in args.models.split(",") if m.strip()]
        cond_names = [c.strip() for c in args.conditions.split(",") if c.strip()]
        t_filter = [t.strip() for t in args.task_ids.split(",") if t.strip()] or None
        reps = 1 if (args.pilot and "--reps" not in sys.argv) else args.reps
        spec_list = [
            {"model_key": mk, "condition": cn, "task_ids": t_filter, "reps": reps}
            for mk in model_keys
            for cn in cond_names
        ]

    # Organize batches per provider
    provider_batches = defaultdict(list)
    total_expected = 0
    total_pending = 0
    uses_any_prime = False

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
        enforce_no_pro_guard(profile)

        cinfo = conditions[cn]
        if cinfo.get("uses_prime_turn"):
            uses_any_prime = True
            if profile["provider"] != "minimax-cn":
                raise ValueError(f"ZH-Prime is MiniMax-M4 only (got {mk})")

        if item["task_ids"] is None:
            selected_tasks = all_tasks
        else:
            selected_tasks = sort_tasks_for_warmup([tasks_by_id[tid] for tid in item["task_ids"] if tid in tasks_by_id])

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
                    "uses_prime_turn": bool(cinfo.get("uses_prime_turn", False)),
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

    prime_anchor = None
    if uses_any_prime:
        if os.path.exists(args.prime_anchor):
            with open(args.prime_anchor, "r", encoding="utf-8") as f:
                prime_anchor = json.load(f)
        else:
            raise FileNotFoundError(f"ZH-Prime requested but prime anchor not found: {args.prime_anchor}")

    mode_str = "FORMAL-V2(109)" if args.formal_v2 else ("PILOT" if args.pilot else "CUSTOM")
    print(
        f"[plan] mode={mode_str} output={args.output} expected={total_expected} "
        f"already_done={len(done_keys)} pending={total_pending} "
        f"providers={list(provider_batches.keys())} workers=(mm:{args.minimax_workers}, ds:{args.deepseek_workers}) "
        f"timeout={args.timeout}s",
        flush=True,
    )

    if args.dry_run:
        for prov, batches in provider_batches.items():
            w = args.minimax_workers if prov == "minimax-cn" else args.deepseek_workers
            p_total = sum(len(jl) for b in batches for _, jl in b["task_queues"])
            print(f"\n  === Provider Lane: {prov} (workers={w}, pending={p_total}) ===", flush=True)
            prev_sys = None
            for b in batches:
                sys_s = b["task_queues"][0][1][0]["system_prompt"]
                reuses = (sys_s == prev_sys)
                prev_sys = sys_s
                b_cnt = sum(len(jl) for _, jl in b["task_queues"])
                t_summary = ", ".join(f"{tid}(r{jl[0]['rep']}..r{jl[-1]['rep']})" for tid, jl in b["task_queues"])
                print(
                    f"    batch: {b['model_key']:14s} | {b['condition']:11s} | max_tok={b['profile']['max_tokens']} | "
                    f"n={b_cnt:2d} | sys_chain={'REUSE_HOT' if reuses else 'WARM_FIRST'} | tasks=[{t_summary}]",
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
                print("[fatal] MINIMAX_API_KEY (or MINIMAX_CN_API_KEY) not found in environment", file=sys.stderr)
                sys.exit(2)
            keys_by_provider[prov] = k
        elif prov == "deepseek":
            k = load_deepseek_key()
            if not k:
                print("[fatal] DEEPSEEK_API_KEY not found in environment", file=sys.stderr)
                sys.exit(2)
            keys_by_provider[prov] = k

    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    write_lock = threading.Lock()
    cfg = {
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
            status_tag = "OK" if rec["ok"] else ("TERM_FAIL" if rec.get("terminal") else "FAIL")
            trunc_tag = " [TRUNC]" if rec.get("truncated") else ""
            print(
                f"[{comp:3d}/{total_pending}] {status_tag}{trunc_tag} ({phase_tag}) "
                f"{rec['model_key']:14s} | {rec['task_id']:12s} | {rec['condition']:11s} | r{rec['rep']} | "
                f"in={in_tot} rd={c_read}({c_rate}) th={rec['thinking_tokens']} out={rec['output_tokens']} "
                f"zh={zh_r} t={rec['elapsed_s']}s"
                + (f" err={rec['error']}" if not rec["ok"] else ""),
                flush=True,
            )

    # Launch independent provider lanes in parallel!
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(provider_batches)) as lane_ex:
        lane_futs = {}
        for prov, batches in provider_batches.items():
            w = args.minimax_workers if prov == "minimax-cn" else args.deepseek_workers
            fut = lane_ex.submit(
                run_provider_lane, prov, batches, keys_by_provider[prov], w, cfg, prime_anchor, record_result
            )
            lane_futs[fut] = prov
        for fut in concurrent.futures.as_completed(lane_futs):
            prov = lane_futs[fut]
            fut.result()  # re-raise any unexpected lane exception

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
