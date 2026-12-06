#!/usr/bin/env python3
"""
Phase 2 Unblinded Dual-Model Statistical & Mechanism Audit Script.
Reads locked double-blind scores (blind_scores_v2.json) and independent-ID
double-blind thinking tags (blind_thinking_tags_v2.json), joins with unblinded
keys, raw_runs.jsonl, and process_metrics.json, and runs task-stratified
Monte-Carlo permutation tests (20,000 perms) + Bootstrap 95% CIs (10,000 reps).
"""

import hashlib
import json
import math
import os
import random
import re
import statistics
from collections import Counter, defaultdict

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(REPO_ROOT, "data", "v2")
REVIEW = DATA_DIR
RESULTS = DATA_DIR

SEED = 20261206
N_PERM = 20000
N_BOOT = 10000

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
LATIN_RE = re.compile(r"[A-Za-z]")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def classify_tok(tok):
    if not tok:
        return "other"
    if CJK_RE.search(tok):
        return "zh"
    if LATIN_RE.search(tok):
        return "en"
    return "other"


def analyze_logprobs(lp_list):
    if not lp_list:
        return None
    t0 = lp_list[0]
    top = t0.get("top_logprobs") or []
    p_zh = sum(x.get("prob", 0.0) for x in top if classify_tok(x.get("token", "")) == "zh")
    p_en = sum(x.get("prob", 0.0) for x in top if classify_tok(x.get("token", "")) == "en")
    p_oth = sum(x.get("prob", 0.0) for x in top if classify_tok(x.get("token", "")) == "other")
    zh_lps = [x["logprob"] for x in top if classify_tok(x.get("token", "")) == "zh"]
    en_lps = [x["logprob"] for x in top if classify_tok(x.get("token", "")) == "en"]
    top_zh_lp = max(zh_lps) if zh_lps else None
    top_en_lp = max(en_lps) if en_lps else None
    # Also check across first 3 tokens for first non-other token
    first_lang = classify_tok(t0.get("token", ""))
    first_non_other_lang = first_lang
    first_non_other_idx = 0
    for idx, item in enumerate(lp_list):
        c = classify_tok(item.get("token", ""))
        if c != "other":
            first_non_other_lang = c
            first_non_other_idx = idx
            break
    gap = None
    if top_zh_lp is not None and top_en_lp is not None:
        gap = top_zh_lp - top_en_lp
    return {
        "tok0": t0.get("token", ""),
        "tok0_lang": first_lang,
        "tok0_prob": t0.get("prob", 0.0),
        "tok0_logprob": t0.get("logprob", 0.0),
        "first_lang": first_non_other_lang,
        "first_lang_idx": first_non_other_idx,
        "p_zh_top5": p_zh,
        "p_en_top5": p_en,
        "p_other_top5": p_oth,
        "has_zh_top5": len(zh_lps) > 0,
        "has_en_top5": len(en_lps) > 0,
        "top_zh_lp": top_zh_lp,
        "top_en_lp": top_en_lp,
        "lp_gap_zh_minus_en": gap,
        "top5": [(x.get("token", ""), round(x.get("prob", 0.0), 4), round(x.get("logprob", 0.0), 3)) for x in top],
    }


def summarize_nums(vals):
    xs = [x for x in vals if x is not None and not (isinstance(x, float) and math.isnan(x))]
    if not xs:
        return {"n": 0, "mean": None, "sd": None, "median": None, "min": None, "max": None}
    xs_s = sorted(xs)
    n = len(xs_s)
    mean = sum(xs_s) / n
    sd = statistics.stdev(xs_s) if n > 1 else 0.0
    med = statistics.median(xs_s)
    return {
        "n": n,
        "mean": round(mean, 4),
        "sd": round(sd, 4),
        "median": round(med, 4),
        "min": round(xs_s[0], 4),
        "max": round(xs_s[-1], 4),
    }


def stratified_diff_test(records_a, records_b, metric_fn, tasks=None, seed=SEED):
    """
    Task-stratified difference in means (mean_A - mean_B), weighted equally across
    included tasks (or pooled if strata weights are equal). Specifically computes
    both:
      - stratum-weighted diff (mean across tasks of (mean_A_t - mean_B_t), weighting each
        stratum by harmonic-like or n_t; here we compute:
        1) equal-task-weight mean diff (each shared task gets weight 1/K),
        2) total-n weighted diff = sum_t w_t (mean_A_t - mean_B_t) where w_t = (nA_t+nB_t)/N,
        3) raw pooled diff (mean(A) - mean(B)), and run permutation within each task stratum!)
    For permutation p-value, permuting group labels within each task stratum preserves
    stratum sizes (nA_t, nB_t); we use the stratum-size weighted statistic (equivalent to
    pooled diff when nA_t/nB_t ratio is constant across tasks, and clean Cochran-Mantel-Haenszel
    precision-weighted statistic w_t = (nA_t * nB_t) / (nA_t + nB_t) when imbalanced!).
    We report:
      - obs_pooled: mean(A_all) - mean(B_all) on shared tasks
      - obs_cmh: precision-weighted (nA*nB/(nA+nB)) stratified diff across shared tasks
      - p_perm_two_sided (based on obs_cmh, which is invariant to stratum-size imbalance!)
      - boot_ci95_cmh: [lo, hi] stratified bootstrap 95% CI for obs_cmh
      - boot_ci95_pooled: [lo, hi] stratified bootstrap 95% CI for obs_pooled
    """
    rng = random.Random(seed)
    by_task_a = defaultdict(list)
    by_task_b = defaultdict(list)
    for r in records_a:
        v = metric_fn(r)
        if v is not None:
            by_task_a[r["task_id"]].append(float(v))
    for r in records_b:
        v = metric_fn(r)
        if v is not None:
            by_task_b[r["task_id"]].append(float(v))

    if tasks is None:
        shared_tasks = sorted(set(by_task_a.keys()) & set(by_task_b.keys()))
    else:
        shared_tasks = [t for t in tasks if by_task_a[t] and by_task_b[t]]

    if not shared_tasks:
        return {"n_a": 0, "n_b": 0, "shared_tasks": [], "error": "no_shared_strata"}

    strata = []
    all_a, all_b = [], []
    for t in shared_tasks:
        xa = by_task_a[t]
        xb = by_task_b[t]
        all_a.extend(xa)
        all_b.extend(xb)
        w = (len(xa) * len(xb)) / (len(xa) + len(xb))
        strata.append((t, xa, xb, w))

    w_sum = sum(s[3] for s in strata)
    obs_cmh = sum(s[3] * (sum(s[1]) / len(s[1]) - sum(s[2]) / len(s[2])) for s in strata) / w_sum
    obs_eq = sum((sum(s[1]) / len(s[1]) - sum(s[2]) / len(s[2])) for s in strata) / len(strata)
    obs_pooled = (sum(all_a) / len(all_a)) - (sum(all_b) / len(all_b))
    mean_a = sum(all_a) / len(all_a)
    mean_b = sum(all_b) / len(all_b)

    # Check if zero variance across all strata
    all_const = all(len(set(s[1] + s[2])) <= 1 for s in strata)
    if all_const:
        return {
            "n_a": len(all_a),
            "n_b": len(all_b),
            "shared_tasks": shared_tasks,
            "mean_a": round(mean_a, 4),
            "mean_b": round(mean_b, 4),
            "diff_pooled": round(obs_pooled, 4),
            "diff_cmh": round(obs_cmh, 4),
            "diff_eq_task": round(obs_eq, 4),
            "p_perm_two_sided": 1.0,
            "boot_ci95_cmh": [round(obs_cmh, 4), round(obs_cmh, 4)],
            "boot_ci95_pooled": [round(obs_pooled, 4), round(obs_pooled, 4)],
        }

    # Stratified permutation test
    ge = 0
    abs_obs = abs(obs_cmh)
    eps = 1e-12
    # Prebuild combined arrays
    comb_strata = [(s[1] + s[2], len(s[1]), len(s[2]), s[3]) for s in strata]
    for _ in range(N_PERM):
        num = 0.0
        for comb, na, nb, w in comb_strata:
            # sample na elements without replacement via partial Fisher-Yates or random.sample
            # comb is small (<=8), random.shuffle on copy is very fast
            arr = comb[:]
            rng.shuffle(arr)
            ma = sum(arr[:na]) / na
            mb = sum(arr[na:]) / nb
            num += w * (ma - mb)
        stat = num / w_sum
        if abs(stat) >= abs_obs - eps:
            ge += 1
    p_perm = (ge + 1) / (N_PERM + 1)

    # Stratified bootstrap 95% CI
    boot_cmh = []
    boot_pooled = []
    tot_a = len(all_a)
    tot_b = len(all_b)
    for _ in range(N_BOOT):
        num = 0.0
        sa_sum = 0.0
        sb_sum = 0.0
        for _, xa, xb, w in strata:
            na, nb = len(xa), len(xb)
            ba = [xa[rng.randrange(na)] for _ in range(na)]
            bb = [xb[rng.randrange(nb)] for _ in range(nb)]
            sa = sum(ba)
            sb = sum(bb)
            sa_sum += sa
            sb_sum += sb
            num += w * (sa / na - sb / nb)
        boot_cmh.append(num / w_sum)
        boot_pooled.append(sa_sum / tot_a - sb_sum / tot_b)

    boot_cmh.sort()
    boot_pooled.sort()
    lo_idx = int(0.025 * N_BOOT)
    hi_idx = int(0.975 * N_BOOT) - 1
    return {
        "n_a": len(all_a),
        "n_b": len(all_b),
        "shared_tasks": shared_tasks,
        "mean_a": round(mean_a, 4),
        "mean_b": round(mean_b, 4),
        "diff_pooled": round(obs_pooled, 4),
        "diff_cmh": round(obs_cmh, 4),
        "diff_eq_task": round(obs_eq, 4),
        "p_perm_two_sided": round(p_perm, 5),
        "boot_ci95_cmh": [round(boot_cmh[lo_idx], 4), round(boot_cmh[hi_idx], 4)],
        "boot_ci95_pooled": [round(boot_pooled[lo_idx], 4), round(boot_pooled[hi_idx], 4)],
    }


def pearson_r(xs, ys):
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def rankdata(xs):
    pairs = sorted(enumerate(xs), key=lambda kv: kv[1])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(pairs):
        j = i
        while j + 1 < len(pairs) and pairs[j + 1][1] == pairs[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[pairs[k][0]] = avg_rank
        i = j + 1
    return ranks


def spearman_r(xs, ys):
    if len(xs) < 2:
        return None
    return pearson_r(rankdata(xs), rankdata(ys))


def main():
    # 1. Verify locked hashes
    scores_path = os.path.join(REVIEW, "blind_scores_v2.json")
    tags_path = os.path.join(REVIEW, "blind_thinking_tags_v2.json")
    scores_sha = sha256_file(scores_path)
    tags_sha = sha256_file(tags_path)
    assert scores_sha == "5478E0F3AC07B8AB0D2A630A9A55F95A534DBE31CF0272A892D552EA6A01860C", f"Score SHA mismatch: {scores_sha}"
    assert tags_sha == "A04E6394256A9BCC70078A13017635EE83066BC626D94DF876B224AF9E5ED28C", f"Tags SHA mismatch: {tags_sha}"

    # 2. Load all sources
    scores_raw = json.load(open(scores_path, encoding="utf-8"))
    tags_raw = json.load(open(tags_path, encoding="utf-8"))
    blind_key = json.load(open(os.path.join(RESULTS, "blind_key.json"), encoding="utf-8"))
    think_key = json.load(open(os.path.join(RESULTS, "blind_thinking_key.json"), encoding="utf-8"))
    pm = json.load(open(os.path.join(RESULTS, "process_metrics.json"), encoding="utf-8"))
    runs_path = os.path.join(RESULTS, "raw_runs.jsonl")
    if not os.path.exists(runs_path):
        runs_path = os.path.join(RESULTS, "runs_metadata.jsonl")
    with open(runs_path, encoding="utf-8") as f:
        raw_runs = [json.loads(line) for line in f if line.strip()]

    # Build lookup maps
    raw_by_rid = {r["run_id"]: r for r in raw_runs}
    pm_by_rid = {r["run_id"]: r for r in pm["runs"]}

    # Normalize scores_raw & tags_raw (could be dict or list)
    scores_list = scores_raw["scores"] if isinstance(scores_raw, dict) and "scores" in scores_raw else (list(scores_raw.values()) if isinstance(scores_raw, dict) else scores_raw)
    tags_list = tags_raw["tags"] if isinstance(tags_raw, dict) and "tags" in tags_raw else (list(tags_raw.values()) if isinstance(tags_raw, dict) else tags_raw)

    score_by_rid = {}
    for s in scores_list:
        bid = s["blind_id"]
        meta = blind_key[bid]
        rid = meta["run_id"]
        assert s["task_id"] == meta["task_id"], f"Task mismatch {bid}"
        score_by_rid[rid] = (bid, s, meta)

    tag_by_rid = {}
    for t in tags_list:
        tid = t["thinking_blind_id"]
        meta = think_key[tid]
        rid = meta["run_id"]
        assert t["task_id"] == meta["task_id"], f"Think task mismatch {tid}"
        tag_by_rid[rid] = (tid, t, meta)

    assert len(raw_by_rid) == 109
    assert set(raw_by_rid) == set(pm_by_rid) == set(score_by_rid) == set(tag_by_rid)

    # 3. Build unified dataset
    records = []
    for rid in sorted(raw_by_rid):
        raw = raw_by_rid[rid]
        p = pm_by_rid[rid]
        bid, sc, bmeta = score_by_rid[rid]
        tid, tg, tmeta = tag_by_rid[rid]

        # Extract exact decoy flags from blind_scores_v2.json schema
        decoy_ids = sc.get("decoy_fp_ids") or []
        d1_fp = "D1" in decoy_ids
        d2_fp = "D2" in decoy_ids
        other_fp_list = sc.get("other_fp") or []
        other_fp = len(other_fp_list) if isinstance(other_fp_list, list) else int(other_fp_list or 0)
        any_decoy_fp = bool(sc.get("decoy_fp_count", 0) > 0 or d1_fp or d2_fp)
        leak_str = (sc.get("leak_cues") or "").strip() if isinstance(sc.get("leak_cues"), str) else str(sc.get("leak_cues") or "")

        lp_reason = analyze_logprobs(raw.get("first_reasoning_logprobs"))
        lp_content = analyze_logprobs(raw.get("first_content_logprobs"))

        empty_ans = bool(p["empty_answer"])
        trunc = bool(raw["truncated"])
        partial_trunc = trunc and (not empty_ans)
        zh_char = p["cot_lang_clean"]["zh_char_ratio"]
        zh_unit = p["cot_lang_clean"]["zh_unit_ratio"]
        drift = p["drift"]

        rec = {
            "run_id": rid,
            "blind_id": bid,
            "thinking_blind_id": tid,
            "model_key": p["model_key"],
            "model": raw["model"],
            "provider": raw["provider"],
            "task_id": p["task_id"],
            "track": p["track"],
            "condition": p["condition"],
            "prompt_lang": p["prompt_lang"],
            "has_lang_rule": p["has_lang_rule"],
            "rule_position": p["rule_position"],
            "uses_prime_turn": p["uses_prime_turn"],
            "rep": p["rep"],
            "stop_reason": raw["stop_reason"],
            "truncated": trunc,
            "empty_answer": empty_ans,
            "partial_trunc": partial_trunc,
            "elapsed_s": raw["elapsed_s"],
            "input_tokens_total": raw["input_tokens_total"],
            "cache_creation_input_tokens": raw["cache_creation_input_tokens"],
            "cache_read_input_tokens": raw["cache_read_input_tokens"],
            "cache_hit_rate": p["cache_hit_rate"],
            "thinking_tokens": raw["thinking_tokens"],
            "output_tokens": raw["output_tokens"],
            "answer_tokens_est": raw["answer_tokens_est"],
            "thinking_chars": raw["thinking_chars"],
            "answer_chars": raw["answer_chars"],
            "zh_char_ratio": zh_char,
            "zh_unit_ratio": zh_unit,
            "dominant_cot_lang": p["dominant_cot_lang"],
            "dominant_cot_lang_unit": p["dominant_cot_lang_unit"],
            "cot_compliance_bucket": p["cot_compliance_bucket"],
            "initial_lang": drift.get("initial_lang"),
            "zh_to_en_drift": bool(drift.get("zh_to_en_drift")),
            "en_to_zh_drift": bool(drift.get("en_to_zh_drift")),
            "late_zh_to_en_drift": bool(drift.get("late_zh_to_en_drift")),
            "drift_raw": drift,
            "rule_chatter_count": p["rule_chatter_count"],
            "rule_chatter_char_ratio": p["rule_chatter_char_ratio"],
            "auto_sub_corr": p["substantive_correction_count"],
            "auto_sub_corr_per_1k": p["substantive_correction_per_1k_think_tok"],
            "auto_filler": p["filler_hesitation_count"],
            "auto_verif": p["verification_check_count"],
            # Blind answer score fields
            "score": float(sc["score"]),
            "zh_naturalness": sc.get("zh_naturalness"),
            "abnormal_type": sc.get("abnormal_type"),
            "d1_fp": d1_fp,
            "d2_fp": d2_fp,
            "any_decoy_fp": any_decoy_fp,
            "other_fp": other_fp,
            "leak_cues": leak_str,
            "score_notes": sc.get("notes") or "",
            "score_raw": sc,
            # Blind thinking tag fields
            "true_backtracking": bool(tg["true_backtracking"]),
            "true_backtrack_count": int(tg["true_backtrack_count"]),
            "backtrack_types": tg["backtrack_types"],
            "overthinking_regression": bool(tg["overthinking_regression"]),
            "regression_type": tg["regression_type"],
            "caught_slip_count": int(tg["caught_slip_count"]),
            "uncaught_slip_count": int(tg["uncaught_slip_count"]),
            "decoy_retraction": bool(tg["decoy_retraction"]),
            "retracted_decoys": tg["retracted_decoys"],
            "cot_cut_off": bool(tg["cot_cut_off"]),
            "think_summary": tg["evidence_summary"],
            # Logprobs
            "lp_reason": lp_reason,
            "lp_content": lp_content,
        }
        records.append(rec)

    # First sanity check: what keys are in score_raw to make sure we parsed D1/D2 FPs accurately!
    print("=== SANITY CHECK: blind_scores_v2 keys by task ===")
    for t in ["hard_code_1", "hard_logic_1", "hard_logic_2", "hard_zh_1"]:
        sub = [r for r in records if r["task_id"] == t]
        print(f"  {t}: keys={sorted(sub[0]['score_raw'].keys())}")
        print(f"    d1_fp={sum(r['d1_fp'] for r in sub)}, d2_fp={sum(r['d2_fp'] for r in sub)}, other_fp_runs={sum(1 for r in sub if r['other_fp']>0)}")
        if t in ("hard_code_1", "hard_zh_1"):
            for r in sub:
                sr = r["score_raw"]
                for k, v in sr.items():
                    if "fp" in k.lower() or "decoy" in k.lower():
                        if v:
                            print(f"      {r['blind_id']} ({r['model_key']}/{r['condition']}): {k}={v}")

    zh_d1 = sum(r["d1_fp"] for r in records if r["task_id"] == "hard_zh_1")
    zh_d2 = sum(r["d2_fp"] for r in records if r["task_id"] == "hard_zh_1")
    zh_oth = sum(1 for r in records if r["task_id"] == "hard_zh_1" and r["other_fp"] > 0)
    print(f"  VERIFIED hard_zh_1: D1={zh_d1}, D2={zh_d2}, other_fp_runs={zh_oth}")

    out = {
        "audit_hashes": {
            "blind_scores_v2.json": scores_sha,
            "blind_thinking_tags_v2.json": tags_sha,
        },
        "n_total": len(records),
    }

    # Helper to summarize a group of records
    def group_stats(recs):
        n = len(recs)
        if n == 0:
            return {"n": 0}
        nt = [r for r in recs if not r["truncated"]]
        ne = [r for r in recs if not r["empty_answer"]]
        decoy_recs = [r for r in recs if r["task_id"] in ("hard_code_1", "hard_zh_1")]
        zh1_recs = [r for r in recs if r["task_id"] == "hard_zh_1"]
        code1_recs = [r for r in recs if r["task_id"] == "hard_code_1"]
        tot_in = sum(r["input_tokens_total"] for r in recs)
        tot_cr = sum(r["cache_read_input_tokens"] for r in recs)
        tot_cc = sum(r["cache_creation_input_tokens"] for r in recs)
        return {
            "n": n,
            "n_non_trunc": len(nt),
            "n_non_empty": len(ne),
            "trunc_count": sum(r["truncated"] for r in recs),
            "trunc_rate": round(sum(r["truncated"] for r in recs) / n, 4),
            "empty_count": sum(r["empty_answer"] for r in recs),
            "empty_rate": round(sum(r["empty_answer"] for r in recs) / n, 4),
            "partial_trunc_count": sum(r["partial_trunc"] for r in recs),
            "cot_cut_off_count": sum(r["cot_cut_off"] for r in recs),
            "score_all": summarize_nums([r["score"] for r in recs]),
            "score_non_trunc": summarize_nums([r["score"] for r in nt]),
            "score_non_empty": summarize_nums([r["score"] for r in ne]),
            "perfect10_count": sum(1 for r in recs if r["score"] == 10.0),
            "perfect10_non_trunc_count": sum(1 for r in nt if r["score"] == 10.0),
            "zh_nat": summarize_nums([r["zh_naturalness"] for r in recs]),
            "zh_char_ratio": summarize_nums([r["zh_char_ratio"] for r in recs]),
            "zh_unit_ratio": summarize_nums([r["zh_unit_ratio"] for r in recs]),
            "dom_lang_counts": dict(Counter(r["dominant_cot_lang"] for r in recs)),
            "dom_lang_unit_counts": dict(Counter(r["dominant_cot_lang_unit"] for r in recs)),
            "compliance_counts": dict(Counter(r["cot_compliance_bucket"] for r in recs)),
            "initial_lang_counts": dict(Counter(r["initial_lang"] for r in recs)),
            "zh_to_en_drift_count": sum(r["zh_to_en_drift"] for r in recs),
            "en_to_zh_drift_count": sum(r["en_to_zh_drift"] for r in recs),
            "late_zh_to_en_drift_count": sum(r["late_zh_to_en_drift"] for r in recs),
            "thinking_tokens_all": summarize_nums([r["thinking_tokens"] for r in recs]),
            "thinking_tokens_non_trunc": summarize_nums([r["thinking_tokens"] for r in nt]),
            "answer_tokens_all": summarize_nums([r["answer_tokens_est"] for r in recs]),
            "answer_tokens_non_empty": summarize_nums([r["answer_tokens_est"] for r in ne]),
            "elapsed_s_all": summarize_nums([r["elapsed_s"] for r in recs]),
            "true_bt_rate": round(sum(r["true_backtracking"] for r in recs) / n, 4),
            "true_bt_count": summarize_nums([r["true_backtrack_count"] for r in recs]),
            "true_bt_per_10k_think": summarize_nums([r["true_backtrack_count"] / (r["thinking_tokens"] / 10000.0) if r["thinking_tokens"] > 0 else None for r in recs]),
            "overthink_reg_count": sum(r["overthinking_regression"] for r in recs),
            "overthink_reg_types": dict(Counter(r["regression_type"] for r in recs if r["overthinking_regression"])),
            "decoy_retract_count": sum(r["decoy_retraction"] for r in recs),
            "caught_slips": summarize_nums([r["caught_slip_count"] for r in recs]),
            "uncaught_slips": summarize_nums([r["uncaught_slip_count"] for r in recs]),
            "uncaught_slip_trace_rate": round(sum(1 for r in recs if r["uncaught_slip_count"] > 0) / n, 4),
            "auto_sub_corr": summarize_nums([r["auto_sub_corr"] for r in recs]),
            "auto_sub_corr_per_1k": summarize_nums([r["auto_sub_corr_per_1k"] for r in recs]),
            "rule_chatter_count": summarize_nums([r["rule_chatter_count"] for r in recs]),
            "decoy_fp_any_on_decoy_tasks": f"{sum(r['any_decoy_fp'] for r in decoy_recs)}/{len(decoy_recs)}" if decoy_recs else "0/0",
            "zh1_d1_fp": f"{sum(r['d1_fp'] for r in zh1_recs)}/{len(zh1_recs)}" if zh1_recs else "0/0",
            "zh1_d2_fp": f"{sum(r['d2_fp'] for r in zh1_recs)}/{len(zh1_recs)}" if zh1_recs else "0/0",
            "zh1_other_fp_runs": f"{sum(1 for r in zh1_recs if r['other_fp']>0)}/{len(zh1_recs)}" if zh1_recs else "0/0",
            "code1_decoy_fp": f"{sum(r['any_decoy_fp'] for r in code1_recs)}/{len(code1_recs)}" if code1_recs else "0/0",
            "cache": {
                "input_tokens_total": tot_in,
                "cache_read_input_tokens": tot_cr,
                "cache_creation_input_tokens": tot_cc,
                "weighted_hit_rate": round(tot_cr / tot_in, 4) if tot_in else 0.0,
                "mean_hit_rate": round(sum(r["cache_hit_rate"] for r in recs) / n, 4),
                "output_tokens_total": sum(r["output_tokens"] for r in recs),
                "thinking_tokens_total": sum(r["thinking_tokens"] for r in recs),
            },
        }

    # 4. Summaries by (model), (model, cond), (model, cond, task)
    out["by_model"] = {}
    out["by_model_cond"] = {}
    out["by_model_cond_task"] = {}
    out["by_model_task"] = {}

    for m in ["minimax-m4", "deepseek-flash"]:
        m_recs = [r for r in records if r["model_key"] == m]
        out["by_model"][m] = group_stats(m_recs)
        conds = sorted(set(r["condition"] for r in m_recs))
        for c in conds:
            mc_recs = [r for r in m_recs if r["condition"] == c]
            out["by_model_cond"][f"{m}__{c}"] = group_stats(mc_recs)
            for t in ["hard_code_1", "hard_logic_1", "hard_logic_2", "hard_zh_1"]:
                mct_recs = [r for r in mc_recs if r["task_id"] == t]
                if mct_recs:
                    out["by_model_cond_task"][f"{m}__{c}__{t}"] = group_stats(mct_recs)
        for t in ["hard_code_1", "hard_logic_1", "hard_logic_2", "hard_zh_1"]:
            mt_recs = [r for r in m_recs if r["task_id"] == t]
            out["by_model_task"][f"{m}__{t}"] = group_stats(mt_recs)

    # 5. DeepSeek White-Box First-Token Logprobs Analysis
    ds_recs = [r for r in records if r["model_key"] == "deepseek-flash"]
    lp_summary = {}
    for c in ["EN-Sys", "ZH-Context", "ZH-SysRule", "ZH-UserRule"]:
        sub = [r for r in ds_recs if r["condition"] == c]
        lps = [r["lp_reason"] for r in sub if r["lp_reason"]]
        gaps = [x["lp_gap_zh_minus_en"] for x in lps if x["lp_gap_zh_minus_en"] is not None]
        lp_summary[c] = {
            "n": len(lps),
            "tok0_lang_counts": dict(Counter(x["tok0_lang"] for x in lps)),
            "first_non_other_lang_counts": dict(Counter(x["first_lang"] for x in lps)),
            "p_zh_top5": summarize_nums([x["p_zh_top5"] for x in lps]),
            "p_en_top5": summarize_nums([x["p_en_top5"] for x in lps]),
            "has_zh_in_top5_count": sum(x["has_zh_top5"] for x in lps),
            "has_en_in_top5_count": sum(x["has_en_top5"] for x in lps),
            "lp_gap_when_both_in_top5": summarize_nums(gaps),
            "by_task": {},
        }
        for t in ["hard_code_1", "hard_logic_1", "hard_logic_2", "hard_zh_1"]:
            tsub = [r["lp_reason"] for r in sub if r["task_id"] == t and r["lp_reason"]]
            lp_summary[c]["by_task"][t] = {
                "n": len(tsub),
                "tok0_langs": [x["tok0_lang"] for x in tsub],
                "tok0s": [x["tok0"] for x in tsub],
                "p_zh_mean": round(sum(x["p_zh_top5"] for x in tsub) / len(tsub), 4),
                "p_en_mean": round(sum(x["p_en_top5"] for x in tsub) / len(tsub), 4),
                "has_zh_top5": sum(x["has_zh_top5"] for x in tsub),
                "has_en_top5": sum(x["has_en_top5"] for x in tsub),
                "samples": [{"tok0": x["tok0"], "p_zh": round(x["p_zh_top5"], 4), "p_en": round(x["p_en_top5"], 4), "top5": x["top5"][:3]} for x in tsub],
            }
    out["deepseek_logprobs"] = lp_summary

    # 6. ITT Stratified Permutation Tests + Bootstrap 95% CIs
    def run_contrast_suite(recs_a, recs_b, label, tasks=None):
        nt_a = [r for r in recs_a if not r["truncated"]]
        nt_b = [r for r in recs_b if not r["truncated"]]
        ne_a = [r for r in recs_a if not r["empty_answer"]]
        ne_b = [r for r in recs_b if not r["empty_answer"]]
        return {
            "label": label,
            "score_all": stratified_diff_test(recs_a, recs_b, lambda r: r["score"], tasks),
            "score_non_trunc": stratified_diff_test(nt_a, nt_b, lambda r: r["score"], tasks),
            "score_non_empty": stratified_diff_test(ne_a, ne_b, lambda r: r["score"], tasks),
            "truncated": stratified_diff_test(recs_a, recs_b, lambda r: 1.0 if r["truncated"] else 0.0, tasks),
            "empty_answer": stratified_diff_test(recs_a, recs_b, lambda r: 1.0 if r["empty_answer"] else 0.0, tasks),
            "zh_char_ratio": stratified_diff_test(recs_a, recs_b, lambda r: r["zh_char_ratio"], tasks),
            "zh_nat": stratified_diff_test(recs_a, recs_b, lambda r: r["zh_naturalness"], tasks),
            "thinking_tokens_all": stratified_diff_test(recs_a, recs_b, lambda r: r["thinking_tokens"], tasks),
            "thinking_tokens_non_trunc": stratified_diff_test(nt_a, nt_b, lambda r: r["thinking_tokens"], tasks),
            "answer_tokens_non_empty": stratified_diff_test(ne_a, ne_b, lambda r: r["answer_tokens_est"], tasks),
            "elapsed_s_all": stratified_diff_test(recs_a, recs_b, lambda r: r["elapsed_s"], tasks),
            "true_bt_count": stratified_diff_test(recs_a, recs_b, lambda r: r["true_backtrack_count"], tasks),
            "caught_slips": stratified_diff_test(recs_a, recs_b, lambda r: r["caught_slip_count"], tasks),
            "uncaught_slips": stratified_diff_test(recs_a, recs_b, lambda r: r["uncaught_slip_count"], tasks),
            "overthink_reg": stratified_diff_test(recs_a, recs_b, lambda r: 1.0 if r["overthinking_regression"] else 0.0, tasks),
        }

    itt_tests = {}
    # DeepSeek contrasts (4 tasks)
    ds_by_c = {c: [r for r in ds_recs if r["condition"] == c] for c in ["EN-Sys", "ZH-Context", "ZH-SysRule", "ZH-UserRule"]}
    itt_tests["ds__ZH-SysRule_vs_EN-Sys"] = run_contrast_suite(ds_by_c["ZH-SysRule"], ds_by_c["EN-Sys"], "DeepSeek: ZH-SysRule vs EN-Sys")
    itt_tests["ds__ZH-UserRule_vs_EN-Sys"] = run_contrast_suite(ds_by_c["ZH-UserRule"], ds_by_c["EN-Sys"], "DeepSeek: ZH-UserRule vs EN-Sys")
    itt_tests["ds__ZH-Context_vs_EN-Sys"] = run_contrast_suite(ds_by_c["ZH-Context"], ds_by_c["EN-Sys"], "DeepSeek: ZH-Context vs EN-Sys")
    itt_tests["ds__ZH-SysRule_vs_ZH-Context"] = run_contrast_suite(ds_by_c["ZH-SysRule"], ds_by_c["ZH-Context"], "DeepSeek: ZH-SysRule vs ZH-Context")
    itt_tests["ds__ZH-UserRule_vs_ZH-Context"] = run_contrast_suite(ds_by_c["ZH-UserRule"], ds_by_c["ZH-Context"], "DeepSeek: ZH-UserRule vs ZH-Context")
    itt_tests["ds__ZH-UserRule_vs_ZH-SysRule"] = run_contrast_suite(ds_by_c["ZH-UserRule"], ds_by_c["ZH-SysRule"], "DeepSeek: ZH-UserRule vs ZH-SysRule")
    itt_tests["ds__PooledRule_vs_PooledNoRule"] = run_contrast_suite(
        ds_by_c["ZH-SysRule"] + ds_by_c["ZH-UserRule"],
        ds_by_c["EN-Sys"] + ds_by_c["ZH-Context"],
        "DeepSeek: Pooled ZH-Rule (Sys+User) vs Pooled No-Rule (EN-Sys+ZH-Context)",
    )

    # MiniMax contrasts
    mm_recs = [r for r in records if r["model_key"] == "minimax-m4"]
    mm_by_c = {c: [r for r in mm_recs if r["condition"] == c] for c in ["EN-Sys", "ZH-SysRule", "ZH-UserRule", "ZH-Prime"]}
    itt_tests["mm__ZH-SysRule_vs_EN-Sys"] = run_contrast_suite(mm_by_c["ZH-SysRule"], mm_by_c["EN-Sys"], "MiniMax-M4: ZH-SysRule vs EN-Sys (4 tasks)")
    itt_tests["mm__ZH-UserRule_vs_EN-Sys"] = run_contrast_suite(mm_by_c["ZH-UserRule"], mm_by_c["EN-Sys"], "MiniMax-M4: ZH-UserRule vs EN-Sys (4 tasks)")
    itt_tests["mm__ZH-UserRule_vs_ZH-SysRule"] = run_contrast_suite(mm_by_c["ZH-UserRule"], mm_by_c["ZH-SysRule"], "MiniMax-M4: ZH-UserRule vs ZH-SysRule (4 tasks)")
    three_tasks = ["hard_code_1", "hard_logic_1", "hard_logic_2"]
    itt_tests["mm__ZH-Prime_vs_EN-Sys_3tasks"] = run_contrast_suite(mm_by_c["ZH-Prime"], mm_by_c["EN-Sys"], "MiniMax-M4: ZH-Prime vs EN-Sys (3 tasks)", tasks=three_tasks)
    itt_tests["mm__ZH-Prime_vs_ZH-SysRule_3tasks"] = run_contrast_suite(mm_by_c["ZH-Prime"], mm_by_c["ZH-SysRule"], "MiniMax-M4: ZH-Prime vs ZH-SysRule (3 tasks)", tasks=three_tasks)
    itt_tests["mm__ZH-Prime_vs_ZH-UserRule_3tasks"] = run_contrast_suite(mm_by_c["ZH-Prime"], mm_by_c["ZH-UserRule"], "MiniMax-M4: ZH-Prime vs ZH-UserRule (3 tasks)", tasks=three_tasks)

    # Cross-model contrasts (on 3 shared conditions: EN-Sys, ZH-SysRule, ZH-UserRule)
    mm_shared = [r for r in mm_recs if r["condition"] in ("EN-Sys", "ZH-SysRule", "ZH-UserRule")]
    ds_shared = [r for r in ds_recs if r["condition"] in ("EN-Sys", "ZH-SysRule", "ZH-UserRule")]
    itt_tests["cross__MM_vs_DS_shared3conds"] = run_contrast_suite(mm_shared, ds_shared, "Cross-Model: MiniMax-M4 vs DeepSeek (shared 3 conds, 4 tasks)")
    itt_tests["cross__MM_vs_DS_EN-Sys"] = run_contrast_suite(mm_by_c["EN-Sys"], ds_by_c["EN-Sys"], "Cross-Model: MiniMax-M4 vs DeepSeek (EN-Sys)")
    itt_tests["cross__MM_vs_DS_ZH-SysRule"] = run_contrast_suite(mm_by_c["ZH-SysRule"], ds_by_c["ZH-SysRule"], "Cross-Model: MiniMax-M4 vs DeepSeek (ZH-SysRule)")
    itt_tests["cross__MM_vs_DS_ZH-UserRule"] = run_contrast_suite(mm_by_c["ZH-UserRule"], ds_by_c["ZH-UserRule"], "Cross-Model: MiniMax-M4 vs DeepSeek (ZH-UserRule)")
    out["itt_tests"] = itt_tests

    # 7. As-Treated Analysis (ZH CoT vs EN CoT within each model)
    as_treated = {}
    for m, mrecs in [("minimax-m4", mm_recs), ("deepseek-flash", ds_recs)]:
        zh_char_grp = [r for r in mrecs if r["dominant_cot_lang"] == "zh"]
        en_char_grp = [r for r in mrecs if r["dominant_cot_lang"] == "en"]
        mix_char_grp = [r for r in mrecs if r["dominant_cot_lang"] == "mixed"]
        zh_unit_grp = [r for r in mrecs if r["dominant_cot_lang_unit"] == "zh"]
        en_unit_grp = [r for r in mrecs if r["dominant_cot_lang_unit"] == "en"]
        # Continuous Spearman correlations (within non-truncated and all)
        nt = [r for r in mrecs if not r["truncated"]]
        as_treated[m] = {
            "char_counts_by_task": {
                t: dict(Counter(r["dominant_cot_lang"] for r in mrecs if r["task_id"] == t))
                for t in ["hard_code_1", "hard_logic_1", "hard_logic_2", "hard_zh_1"]
            },
            "unit_counts_by_task": {
                t: dict(Counter(r["dominant_cot_lang_unit"] for r in mrecs if r["task_id"] == t))
                for t in ["hard_code_1", "hard_logic_1", "hard_logic_2", "hard_zh_1"]
            },
            "zh_char_stats": group_stats(zh_char_grp),
            "en_char_stats": group_stats(en_char_grp),
            "mixed_char_stats": group_stats(mix_char_grp),
            "char_ZH_vs_EN": run_contrast_suite(zh_char_grp, en_char_grp, f"{m} As-Treated (char): ZH vs EN"),
            "unit_ZH_vs_EN": run_contrast_suite(zh_unit_grp, en_unit_grp, f"{m} As-Treated (unit): ZH vs EN"),
            "spearman_zh_char_vs_metrics_all": {
                "score": round(spearman_r([r["zh_char_ratio"] for r in mrecs], [r["score"] for r in mrecs]) or 0, 4),
                "thinking_tokens": round(spearman_r([r["zh_char_ratio"] for r in mrecs], [r["thinking_tokens"] for r in mrecs]) or 0, 4),
                "true_bt_count": round(spearman_r([r["zh_char_ratio"] for r in mrecs], [r["true_backtrack_count"] for r in mrecs]) or 0, 4),
                "uncaught_slips": round(spearman_r([r["zh_char_ratio"] for r in mrecs], [r["uncaught_slip_count"] for r in mrecs]) or 0, 4),
            },
            "spearman_zh_char_vs_metrics_non_trunc": {
                "score": round(spearman_r([r["zh_char_ratio"] for r in nt], [r["score"] for r in nt]) or 0, 4),
                "thinking_tokens": round(spearman_r([r["zh_char_ratio"] for r in nt], [r["thinking_tokens"] for r in nt]) or 0, 4),
                "zh_nat": round(spearman_r([r["zh_char_ratio"] for r in nt if r["zh_naturalness"] is not None], [r["zh_naturalness"] for r in nt if r["zh_naturalness"] is not None]) or 0, 4),
            },
        }
    out["as_treated"] = as_treated

    # 8. Correlation between automated process_metrics vs blind-tagged thinking metrics
    out["auto_vs_blind_validation"] = {
        "spearman_auto_sub_corr_vs_blind_true_bt_all": round(
            spearman_r([r["auto_sub_corr"] for r in records], [r["true_backtrack_count"] for r in records]) or 0, 4
        ),
        "pearson_auto_sub_corr_vs_blind_true_bt_all": round(
            pearson_r([r["auto_sub_corr"] for r in records], [r["true_backtrack_count"] for r in records]) or 0, 4
        ),
        "spearman_auto_sub_corr_vs_blind_caught_slips": round(
            spearman_r([r["auto_sub_corr"] for r in records], [r["caught_slip_count"] for r in records]) or 0, 4
        ),
        "spearman_auto_sub_corr_vs_thinking_tokens": round(
            spearman_r([r["auto_sub_corr"] for r in records], [r["thinking_tokens"] for r in records]) or 0, 4
        ),
        "spearman_blind_true_bt_vs_thinking_tokens": round(
            spearman_r([r["true_backtrack_count"] for r in records], [r["thinking_tokens"] for r in records]) or 0, 4
        ),
    }

    # 9. Flagged drift traces + leak_cues + warmup-leak scan + full case-study roster
    drift_cases = []
    for r in records:
        if r["zh_to_en_drift"] or r["en_to_zh_drift"] or r["late_zh_to_en_drift"]:
            raw_rec = raw_by_rid[r["run_id"]]
            if "thinking" in raw_rec:
                raw_t = raw_rec["thinking"]
                h300 = raw_t[:300].replace("\n", " ")
                m300 = raw_t[len(raw_t)//2 : len(raw_t)//2 + 300].replace("\n", " ")
                t300 = raw_t[-300:].replace("\n", " ")
            else:
                h300 = raw_rec.get("thinking_head_300", "")
                m300 = raw_rec.get("thinking_mid_300", "")
                t300 = raw_rec.get("thinking_tail_300", "")
            drift_cases.append({
                "run_id": r["run_id"],
                "blind_id": r["blind_id"],
                "thinking_blind_id": r["thinking_blind_id"],
                "model_key": r["model_key"],
                "condition": r["condition"],
                "task_id": r["task_id"],
                "zh_char_ratio": r["zh_char_ratio"],
                "zh_unit_ratio": r["zh_unit_ratio"],
                "initial_lang": r["initial_lang"],
                "zh_to_en_drift": r["zh_to_en_drift"],
                "en_to_zh_drift": r["en_to_zh_drift"],
                "late_zh_to_en_drift": r["late_zh_to_en_drift"],
                "drift_raw": r["drift_raw"],
                "head_300": h300,
                "mid_300": m300,
                "tail_300": t300,
            })
    out["drift_cases"] = drift_cases

    # Check warmup leak keywords across ALL MiniMax ZH-Prime runs vs other MiniMax runs
    prime_kw = ["大促", "微服务", "绞杀者", "评审纪要", "老旧单体", "扩容响应", "研发总监"]
    prime_leak_scan = []
    for r in mm_recs:
        raw_rec = raw_by_rid[r["run_id"]]
        if "thinking" in raw_rec:
            hits_t = [w for w in prime_kw if w in (raw_rec.get("thinking") or "")]
            hits_a = [w for w in prime_kw if w in (raw_rec.get("final_answer") or "")]
        else:
            hits_t = list(raw_rec.get("prime_leak_hits_thinking") or [])
            hits_a = list(raw_rec.get("prime_leak_hits_answer") or [])
        if hits_t or hits_a or r["leak_cues"]:
            prime_leak_scan.append({
                "run_id": r["run_id"],
                "blind_id": r["blind_id"],
                "thinking_blind_id": r["thinking_blind_id"],
                "condition": r["condition"],
                "task_id": r["task_id"],
                "hits_thinking": hits_t,
                "hits_answer": hits_a,
                "blind_leak_cues": r["leak_cues"],
            })
    out["prime_leak_scan"] = prime_leak_scan

    # Notable case-study roster
    notable = []
    for r in records:
        is_notable = (
            r["score"] < 10.0
            or r["truncated"]
            or r["overthinking_regression"]
            or r["any_decoy_fp"]
            or r["other_fp"] > 0
            or r["decoy_retraction"]
            or bool(r["leak_cues"])
        )
        if is_notable:
            notable.append({
                "run_id": r["run_id"],
                "blind_id": r["blind_id"],
                "thinking_blind_id": r["thinking_blind_id"],
                "model_key": r["model_key"],
                "condition": r["condition"],
                "task_id": r["task_id"],
                "rep": r["rep"],
                "score": r["score"],
                "zh_nat": r["zh_naturalness"],
                "thinking_tokens": r["thinking_tokens"],
                "answer_tokens_est": r["answer_tokens_est"],
                "elapsed_s": round(r["elapsed_s"], 1),
                "zh_char_ratio": round(r["zh_char_ratio"], 3),
                "dom_lang": r["dominant_cot_lang"],
                "stop_reason": r["stop_reason"],
                "truncated": r["truncated"],
                "empty_answer": r["empty_answer"],
                "cot_cut_off": r["cot_cut_off"],
                "overthink_reg": r["overthinking_regression"],
                "reg_type": r["regression_type"],
                "true_bt_count": r["true_backtrack_count"],
                "caught_slips": r["caught_slip_count"],
                "uncaught_slips": r["uncaught_slip_count"],
                "d1_fp": r["d1_fp"],
                "d2_fp": r["d2_fp"],
                "other_fp": r["other_fp"],
                "decoy_retract": r["decoy_retraction"],
                "retracted_decoys": r["retracted_decoys"],
                "leak_cues": r["leak_cues"],
            })
    out["notable_cases"] = notable

    # Save JSON when WRITE_STATS_OUT=1; otherwise assert 100% match against committed snapshot
    out_path = os.path.join(REVIEW, "stats_v2_out.json")
    if os.environ.get("WRITE_STATS_OUT") == "1":
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"\nSAVED {out_path}")
    else:
        committed = json.load(open(out_path, encoding="utf-8"))
        roundtripped = json.loads(json.dumps(out, ensure_ascii=False))
        assert roundtripped == committed, "Phase 2 stats mismatch vs committed stats_v2_out.json!"
        print("\n[VERIFIED] Phase 2: 100% exact match with committed data/v2/stats_v2_out.json")

    # Pretty-print executive tables to stdout
    print("\n" + "=" * 90)
    print("1. BY MODEL × CONDITION OVERVIEW")
    print("=" * 90)
    hdr = f"{'Model/Cond':30s} | {'n':>2s} | {'zh_ch':>5s} | {'zh_un':>5s} | {'dom(Z/M/E)':>10s} | {'score(all)':>10s} | {'score(NT)':>10s} | {'trunc':>5s} | {'empty':>5s} | {'think_tok':>9s} | {'nat':>5s} | {'bt':>4s} | {'unc':>4s}"
    print(hdr)
    print("-" * len(hdr))
    for k in sorted(out["by_model_cond"]):
        g = out["by_model_cond"][k]
        dc = g["dom_lang_counts"]
        dom_s = f"{dc.get('zh',0)}/{dc.get('mixed',0)}/{dc.get('en',0)}"
        sc_a = f"{g['score_all']['mean']:.3f}"
        sc_nt = f"{g['score_non_trunc']['mean']:.3f}({g['n_non_trunc']})" if g["score_non_trunc"]["mean"] is not None else "N/A"
        nat = f"{g['zh_nat']['mean']:.2f}" if g["zh_nat"]["mean"] is not None else "N/A"
        print(
            f"{k:30s} | {g['n']:2d} | {g['zh_char_ratio']['mean']:5.3f} | {g['zh_unit_ratio']['mean']:5.3f} | {dom_s:>10s} | {sc_a:>10s} | {sc_nt:>10s} | {g['trunc_count']:2d}/{g['n']:<2d} | {g['empty_count']:2d}/{g['n']:<2d} | {g['thinking_tokens_all']['mean']:9.0f} | {nat:>5s} | {g['true_bt_count']['mean']:4.2f} | {g['uncaught_slips']['mean']:4.2f}"
        )

    print("\n" + "=" * 90)
    print("2. BY MODEL × TASK × CONDITION (MANIPULATION & PER-TASK PERFORMANCE)")
    print("=" * 90)
    for m in ["minimax-m4", "deepseek-flash"]:
        print(f"\n--- {m} ---")
        for t in ["hard_code_1", "hard_logic_1", "hard_logic_2", "hard_zh_1"]:
            for c in ["EN-Sys", "ZH-Context", "ZH-SysRule", "ZH-UserRule", "ZH-Prime"]:
                k = f"{m}__{c}__{t}"
                if k not in out["by_model_cond_task"]:
                    continue
                g = out["by_model_cond_task"][k]
                dc = g["dom_lang_counts"]
                dom_s = f"{dc.get('zh',0)}/{dc.get('mixed',0)}/{dc.get('en',0)}"
                nat = f"{g['zh_nat']['mean']:.2f}" if g["zh_nat"]["mean"] is not None else "N/A"
                print(
                    f"  {t:12s} | {c:11s} | n={g['n']} | zh_ch={g['zh_char_ratio']['mean']:.3f} | dom={dom_s:5s} | sc={g['score_all']['mean']:5.2f} (NT={g['score_non_trunc']['mean'] if g['score_non_trunc']['mean'] is not None else -1:5.2f}) | tr={g['trunc_count']}/{g['n']} em={g['empty_count']}/{g['n']} | thk={g['thinking_tokens_all']['mean']:6.0f} | nat={nat} | bt={g['true_bt_count']['mean']:.2f} | unc={g['uncaught_slips']['mean']:.2f}"
                )

    print("\n" + "=" * 90)
    print("3. DEEPSEEK WHITE-BOX FIRST-TOKEN LOGPROBS")
    print("=" * 90)
    for c, v in out["deepseek_logprobs"].items():
        print(
            f"  {c:11s}: tok0_lang={v['tok0_lang_counts']} | P_zh_top5={v['p_zh_top5']['mean']:.4f} (med {v['p_zh_top5']['median']:.4f}) | P_en_top5={v['p_en_top5']['mean']:.4f} | has_zh_top5={v['has_zh_in_top5_count']}/{v['n']} | has_en_top5={v['has_en_in_top5_count']}/{v['n']}"
        )
        for t, tv in v["by_task"].items():
            print(f"    {t:12s}: tok0={tv['tok0s']} | P_zh={tv['p_zh_mean']:.4f} | P_en={tv['p_en_mean']:.4f} | zh_in_top5={tv['has_zh_top5']}/{tv['n']} | en_in_top5={tv['has_en_top5']}/{tv['n']}")

    print("\n" + "=" * 90)
    print("4. KEY STRATIFIED PERMUTATION TESTS + BOOTSTRAP 95% CIs")
    print("=" * 90)
    for k, suite in out["itt_tests"].items():
        print(f"\n[{suite['label']}]")
        for met in ["zh_char_ratio", "score_all", "score_non_trunc", "truncated", "empty_answer", "thinking_tokens_all", "thinking_tokens_non_trunc", "zh_nat", "true_bt_count", "uncaught_slips", "overthink_reg"]:
            res = suite[met]
            if "error" in res:
                print(f"  {met:25s}: {res['error']}")
            else:
                print(
                    f"  {met:25s}: A={res['mean_a']:8.3f} (n={res['n_a']:2d}) vs B={res['mean_b']:8.3f} (n={res['n_b']:2d}) | diff_cmh={res['diff_cmh']:+8.3f} CI95=[{res['boot_ci95_cmh'][0]:+8.3f}, {res['boot_ci95_cmh'][1]:+8.3f}] | p={res['p_perm_two_sided']:.5f}"
                )

    print("\n" + "=" * 90)
    print("5. AS-TREATED (ZH vs EN CoT WITHIN MODEL)")
    print("=" * 90)
    for m, v in out["as_treated"].items():
        print(f"\n--- {m} ---")
        print("  char counts by task:", v["char_counts_by_task"])
        print("  unit counts by task:", v["unit_counts_by_task"])
        print("  Spearman (all):", v["spearman_zh_char_vs_metrics_all"])
        print("  Spearman (non-trunc):", v["spearman_zh_char_vs_metrics_non_trunc"])
        for mode in ["char_ZH_vs_EN", "unit_ZH_vs_EN"]:
            print(f"  [{mode}]")
            for met in ["score_all", "score_non_trunc", "truncated", "thinking_tokens_all", "thinking_tokens_non_trunc", "zh_nat", "true_bt_count", "caught_slips", "uncaught_slips", "overthink_reg"]:
                res = v[mode][met]
                if "error" in res:
                    print(f"    {met:25s}: {res['error']}")
                else:
                    print(
                        f"    {met:25s}: ZH={res['mean_a']:8.3f} (n={res['n_a']:2d}) vs EN={res['mean_b']:8.3f} (n={res['n_b']:2d}) | tasks={res['shared_tasks']} | diff_cmh={res['diff_cmh']:+8.3f} CI95=[{res['boot_ci95_cmh'][0]:+8.3f}, {res['boot_ci95_cmh'][1]:+8.3f}] | p={res['p_perm_two_sided']:.5f}"
                    )

    print("\n" + "=" * 90)
    print("6. CACHE & TOKEN ACCOUNTING")
    print("=" * 90)
    for k in sorted(out["by_model_cond"]):
        c = out["by_model_cond"][k]["cache"]
        print(
            f"  {k:30s}: in={c['input_tokens_total']:8d} | read={c['cache_read_input_tokens']:8d} | create/miss={c['cache_creation_input_tokens']:7d} | hit_w={c['weighted_hit_rate']*100:5.1f}% (mean {c['mean_hit_rate']*100:5.1f}%) | out={c['output_tokens_total']:8d} (think={c['thinking_tokens_total']:8d})"
        )
    for m in ["minimax-m4", "deepseek-flash"]:
        c = out["by_model"][m]["cache"]
        print(
            f"  TOTAL {m:24s}: in={c['input_tokens_total']:8d} | read={c['cache_read_input_tokens']:8d} | create/miss={c['cache_creation_input_tokens']:7d} | hit_w={c['weighted_hit_rate']*100:5.1f}% | out={c['output_tokens_total']:8d} (think={c['thinking_tokens_total']:8d})"
        )

    print("\n" + "=" * 90)
    print("7. AUTO PROCESS METRICS VS BLIND THINKING TAGS VALIDATION")
    print("=" * 90)
    print(json.dumps(out["auto_vs_blind_validation"], indent=2))

    print("\n" + "=" * 90)
    print(f"8. PRIME LEAK SCAN (n={len(prime_leak_scan)}) & DRIFT CASES (n={len(drift_cases)})")
    print("=" * 90)
    for x in prime_leak_scan:
        print("  LEAK:", x)
    for d in drift_cases:
        print(
            f"  DRIFT: {d['run_id']} ({d['blind_id']}/{d['thinking_blind_id']}) zh_ch={d['zh_char_ratio']:.3f} init={d['initial_lang']} z2e={d['zh_to_en_drift']} e2z={d['en_to_zh_drift']} late={d['late_zh_to_en_drift']} raw={d['drift_raw']}"
        )

    print("\n" + "=" * 90)
    print(f"9. NOTABLE CASES ROSTER (n={len(notable)})")
    print("=" * 90)
    for x in notable:
        print(
            f"  {x['blind_id']}/{x['thinking_blind_id']} | {x['model_key']:14s} | {x['condition']:11s} | {x['task_id']:12s} r{x['rep']} | sc={x['score']:5.2f} nat={str(x['zh_nat']):4s} | thk={x['thinking_tokens']:5d} ans={x['answer_tokens_est']:4d} | zh={x['zh_char_ratio']:.3f}({x['dom_lang']}) | tr={int(x['truncated'])} em={int(x['empty_answer'])} cut={int(x['cot_cut_off'])} reg={x['reg_type']} | bt={x['true_bt_count']} cs={x['caught_slips']} us={x['uncaught_slips']} | D1={int(x['d1_fp'])} D2={int(x['d2_fp'])} oth={x['other_fp']} ret={x['retracted_decoys']} leak={x['leak_cues']}"
        )


if __name__ == "__main__":
    main()
