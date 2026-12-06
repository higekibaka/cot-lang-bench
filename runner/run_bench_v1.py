#!/usr/bin/env python3
"""
Batch benchmark runner for the MiniMax-M4 2x2 CoT language factorial experiment.
- Protocol: Anthropic-compatible endpoint (https://api.minimax.cn/anthropic/v1/messages),
  matching standard MiniMax Anthropic-compatible configuration (model=MiniMax-M4,
  thinking=adaptive, effort=xhigh).
- Supports concurrency, checkpoint resume by (task_id, condition, rep), retries with
  exponential backoff, and zero secret leakage.
"""
import argparse
import concurrent.futures
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

DEFAULT_ENDPOINT = "https://api.minimax.cn/anthropic/v1/messages"
DEFAULT_MODEL = "MiniMax-M4"
DEFAULT_EFFORT = "xhigh"
DEFAULT_MAX_TOKENS = 32768
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_TASKS_PATH = os.path.join(REPO_ROOT, "benchmarks", "v1", "tasks.json")
DEFAULT_PROMPTS_PATH = os.path.join(REPO_ROOT, "prompts", "prompts_v1.json")
DEFAULT_OUTPUT_PATH = os.path.join(REPO_ROOT, "results", "v1", "raw_runs.jsonl")


def load_minimax_key() -> str:
    return (os.environ.get("MINIMAX_API_KEY") or os.environ.get("MINIMAX_CN_API_KEY") or "").strip()


def load_tasks(path: str) -> list:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        return data["tasks"]
    raise ValueError(f"Unsupported tasks.json schema in {path}")


def load_prompts(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if "conditions" not in data:
        raise ValueError(f"Missing 'conditions' in {path}")
    return data["conditions"]


def load_completed_keys(output_path: str) -> set:
    """
    H2 fix: Any record with ok=True is final (INCLUDING stop_reason=='max_tokens' with empty
    final_answer) so resume never resamples truncated runs and eliminates survivorship bias.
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
            if rec.get("ok"):
                done.add((rec["task_id"], rec["condition"], int(rec["rep"])))
    return done


def call_anthropic_once(
    endpoint: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    effort: str,
    max_tokens: int,
    timeout: int = 300,
):
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system_prompt,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": effort},
        "messages": [{"role": "user", "content": user_prompt}],
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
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


def run_one_job(job: dict, api_key: str, cfg: dict) -> dict:
    task_id = job["task_id"]
    track = job["track"]
    condition = job["condition"]
    rep = job["rep"]
    run_id = f"{task_id}__{condition}__r{rep}"

    last_err = None
    last_status = None
    total_attempts = 0
    for attempt in range(1, cfg["max_retries"] + 1):
        total_attempts = attempt
        ok, status, elapsed, body, err = call_anthropic_once(
            endpoint=cfg["endpoint"],
            api_key=api_key,
            model=cfg["model"],
            system_prompt=job["system_prompt"],
            user_prompt=job["user_prompt"],
            effort=cfg["effort"],
            max_tokens=cfg["max_tokens"],
            timeout=cfg["timeout"],
        )
        last_status = status
        if ok and isinstance(body, dict):
            thinking_text, final_answer, other_blocks = extract_anthropic_parts(body)
            stop_reason = body.get("stop_reason")
            # Treat base_resp non-zero as API error.
            # H2 fix: stop_reason == "max_tokens" or "tool_use" is a valid final sample even if final_answer == "".
            # Only retry if thinking, final_answer, and other_blocks are all empty and not truncated.
            base_resp = body.get("base_resp") or {}
            if base_resp.get("status_code", 0) not in (0, None):
                last_err = f"base_resp error: {base_resp}"
            elif stop_reason != "max_tokens" and not final_answer.strip() and not thinking_text.strip() and not other_blocks:
                last_err = "Empty thinking, final_answer, and blocks returned"
            else:
                usage = body.get("usage") or {}
                out_details = usage.get("output_tokens_details") or {}
                thinking_tokens = out_details.get("thinking_tokens")
                output_tokens = usage.get("output_tokens")
                input_tokens_total = (
                    (usage.get("input_tokens") or 0)
                    + (usage.get("cache_read_input_tokens") or 0)
                    + (usage.get("cache_creation_input_tokens") or 0)
                )
                return {
                    "run_id": run_id,
                    "task_id": task_id,
                    "track": track,
                    "condition": condition,
                    "prompt_lang": job["prompt_lang"],
                    "has_lang_rule": job["has_lang_rule"],
                    "rep": rep,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "endpoint": cfg["endpoint"],
                    "model": body.get("model") or cfg["model"],
                    "effort": cfg["effort"],
                    "max_tokens": cfg["max_tokens"],
                    "attempts": total_attempts,
                    "elapsed_s": elapsed,
                    "stop_reason": body.get("stop_reason"),
                    "truncated": body.get("stop_reason") == "max_tokens",
                    "usage": usage,
                    "input_tokens_total": input_tokens_total,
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
            last_err = err

        # Retryable check
        retryable = (status is None) or (status in (408, 429, 500, 502, 503, 504)) or ("Empty" in str(last_err))
        if not retryable or attempt == cfg["max_retries"]:
            break
        backoff = min(30.0, (2.0 ** attempt) + random.uniform(0.3, 1.5))
        time.sleep(backoff)

    return {
        "run_id": run_id,
        "task_id": task_id,
        "track": track,
        "condition": condition,
        "prompt_lang": job["prompt_lang"],
        "has_lang_rule": job["has_lang_rule"],
        "rep": rep,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "endpoint": cfg["endpoint"],
        "model": cfg["model"],
        "effort": cfg["effort"],
        "max_tokens": cfg["max_tokens"],
        "attempts": total_attempts,
        "elapsed_s": None,
        "stop_reason": None,
        "truncated": False,
        "usage": None,
        "input_tokens_total": None,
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


def main():
    parser = argparse.ArgumentParser(description="Run 2x2 CoT language benchmark on MiniMax-M4")
    parser.add_argument("--tasks", default=DEFAULT_TASKS_PATH)
    parser.add_argument("--prompts", default=DEFAULT_PROMPTS_PATH)
    parser.add_argument("--output", default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default=DEFAULT_EFFORT)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--timeout", type=int, default=420)
    parser.add_argument("--limit", type=int, default=0, help="Optional cap on pending jobs to run")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    tasks = load_tasks(args.tasks)
    conditions = load_prompts(args.prompts)
    done_keys = load_completed_keys(args.output)

    # Interleave by rep -> task -> condition so prompt cache and rate limits balance well
    cond_order = ["EN-Bare", "EN+Rule", "ZH-Context", "ZH-Full"]
    for c in conditions:
        if c not in cond_order:
            cond_order.append(c)
    cond_order = [c for c in cond_order if c in conditions]

    all_jobs = []
    for rep in range(1, args.reps + 1):
        for cond in cond_order:
            cinfo = conditions[cond]
            for t in tasks:
                key = (t["id"], cond, rep)
                if key in done_keys:
                    continue
                all_jobs.append(
                    {
                        "task_id": t["id"],
                        "track": t.get("track", "unknown"),
                        "condition": cond,
                        "prompt_lang": cinfo["prompt_lang"],
                        "has_lang_rule": cinfo["has_lang_rule"],
                        "system_prompt": cinfo["system_prompt"],
                        "user_prompt": t["prompt"],
                        "rep": rep,
                    }
                )

    total_expected = len(tasks) * len(cond_order) * args.reps
    if args.limit > 0:
        all_jobs = all_jobs[: args.limit]

    print(
        f"[plan] tasks={len(tasks)} conditions={len(cond_order)} reps={args.reps} "
        f"total={total_expected} already_done={len(done_keys)} pending={len(all_jobs)} "
        f"workers={args.workers} effort={args.effort} max_tokens={args.max_tokens}",
        flush=True,
    )

    if args.dry_run:
        for j in all_jobs[:12]:
            print(f"  would run: {j['task_id']} | {j['condition']} | r{j['rep']}", flush=True)
        if len(all_jobs) > 12:
            print(f"  ... ({len(all_jobs) - 12} more)", flush=True)
        return

    if not all_jobs:
        print("[done] All jobs already completed!", flush=True)
        return

    api_key = load_minimax_key()
    if not api_key:
        print("[fatal] MINIMAX_API_KEY (or MINIMAX_CN_API_KEY) not found in environment", file=sys.stderr)
        sys.exit(2)

    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    write_lock = threading.Lock()
    cfg = {
        "endpoint": args.endpoint,
        "model": args.model,
        "effort": args.effort,
        "max_tokens": args.max_tokens,
        "max_retries": args.max_retries,
        "timeout": args.timeout,
    }

    completed = 0
    succeeded = 0
    failed = 0
    t_start = time.perf_counter()

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        fut_map = {ex.submit(run_one_job, job, api_key, cfg): job for job in all_jobs}
        for fut in concurrent.futures.as_completed(fut_map):
            rec = fut.result()
            completed += 1
            if rec["ok"]:
                succeeded += 1
            else:
                failed += 1
            with write_lock:
                with open(args.output, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    f.flush()
            status_tag = "OK" if rec["ok"] else "FAIL"
            trunc_tag = " [TRUNC]" if rec.get("truncated") else ""
            other_tag = f" [OTHER:{len(rec.get('other_blocks') or [])}]" if rec.get("other_blocks") else ""
            print(
                f"[{completed}/{len(all_jobs)}] {status_tag}{trunc_tag}{other_tag} "
                f"{rec['task_id']} | {rec['condition']:10s} | r{rec['rep']} | "
                f"think_tok={rec['thinking_tokens']} out_tok={rec['output_tokens']} "
                f"think_ch={rec['thinking_chars']} ans_ch={rec['answer_chars']} "
                f"t={rec['elapsed_s']}s"
                + (f" err={rec['error']}" if not rec["ok"] else ""),
                flush=True,
            )

    total_s = round(time.perf_counter() - t_start, 2)
    print(
        f"[summary] finished={completed} succeeded={succeeded} failed={failed} "
        f"wall_time={total_s}s output={args.output}",
        flush=True,
    )
    if failed > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
