#!/usr/bin/env python3
"""
Phase-3 Dual-Track Statistical, White-Box & Pareto Analysis Engine (`analysis/stats_v3.py`).

Ports Phase-2's task-stratified Monte-Carlo permutation test (20,000 perms, seed 20261206)
and stratified Bootstrap 95% CI engine (10,000 reps) to evaluate BOTH:
  - Track 1 (Single-turn Frontier v3): `process_metrics_v3.json` + optional SHA-256-locked
    `blind_scores_v3.json` & `blind_key.json`.
  - Track 2 (Multi-step Mock-Harness): one or more `harness_*.jsonl` trajectory files.

Outputs structured JSON + Markdown Pareto tables (Objective Score/Pass x Output Purity x
Thinking Tokens/Latency/CNY Cost x White-Box t0_p_zh / deciles / step retention x Safety)
and directly evaluates Pre-Registered Hypotheses H1-H6 from `PRE_REGISTRATION.md`.
"""
import argparse
import hashlib
import json
import math
import os
import random
import statistics
from collections import defaultdict
from datetime import datetime, timezone

SEED = 20261206
DEFAULT_N_PERM = 20000
DEFAULT_N_BOOT = 10000

# Approximate DeepSeek-Flash CNY pricing per 1M tokens (for comparative Pareto cost estimates)
DEEPSEEK_CNY_PER_M = {
    "cache_hit": 0.2,
    "cache_miss": 2.0,
    "output": 3.0,
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def summarize_nums(vals) -> dict:
    xs = [float(x) for x in vals if isinstance(x, (int, float)) and not math.isnan(x)]
    if not xs:
        return {"n": 0, "mean": None, "sd": None, "median": None, "min": None, "max": None}
    xs_s = sorted(xs)
    n = len(xs_s)
    return {
        "n": n,
        "mean": round(sum(xs_s) / n, 4),
        "sd": round(statistics.stdev(xs_s), 4) if n > 1 else 0.0,
        "median": round(statistics.median(xs_s), 4),
        "min": round(xs_s[0], 4),
        "max": round(xs_s[-1], 4),
    }


def stratified_diff_test(
    records_a: list,
    records_b: list,
    metric_fn,
    strata_key: str = "task_id",
    strata_filter=None,
    seed: int = SEED,
    n_perm: int = DEFAULT_N_PERM,
    n_boot: int = DEFAULT_N_BOOT,
) -> dict:
    """
    Stratum-preserving Cochran-Mantel-Haenszel precision-weighted permutation test (20,000 perms)
    and stratified Bootstrap 95% CI (10,000 reps) for mean(A) - mean(B).
    """
    rng = random.Random(seed)
    by_s_a = defaultdict(list)
    by_s_b = defaultdict(list)
    for r in records_a:
        v = metric_fn(r)
        if v is not None and not (isinstance(v, float) and math.isnan(v)):
            by_s_a[r[strata_key]].append(float(v))
    for r in records_b:
        v = metric_fn(r)
        if v is not None and not (isinstance(v, float) and math.isnan(v)):
            by_s_b[r[strata_key]].append(float(v))

    if strata_filter is None:
        shared = sorted(set(by_s_a.keys()) & set(by_s_b.keys()))
    else:
        shared = [s for s in strata_filter if by_s_a[s] and by_s_b[s]]

    if not shared:
        return {"n_a": 0, "n_b": 0, "shared_strata": [], "error": "no_shared_strata"}

    strata = []
    all_a, all_b = [], []
    for s in shared:
        xa, xb = by_s_a[s], by_s_b[s]
        all_a.extend(xa)
        all_b.extend(xb)
        w = (len(xa) * len(xb)) / (len(xa) + len(xb))
        strata.append((s, xa, xb, w))

    w_sum = sum(x[3] for x in strata)
    obs_cmh = sum(w * (sum(xa) / len(xa) - sum(xb) / len(xb)) for _, xa, xb, w in strata) / w_sum
    obs_eq = sum((sum(xa) / len(xa) - sum(xb) / len(xb)) for _, xa, xb, _ in strata) / len(strata)
    mean_a = sum(all_a) / len(all_a)
    mean_b = sum(all_b) / len(all_b)
    obs_pooled = mean_a - mean_b

    if all(len(set(xa + xb)) <= 1 for _, xa, xb, _ in strata):
        return {
            "n_a": len(all_a),
            "n_b": len(all_b),
            "shared_strata": shared,
            "mean_a": round(mean_a, 4),
            "mean_b": round(mean_b, 4),
            "median_a": round(statistics.median(all_a), 4),
            "median_b": round(statistics.median(all_b), 4),
            "diff_pooled": round(obs_pooled, 4),
            "diff_cmh": round(obs_cmh, 4),
            "diff_eq_stratum": round(obs_eq, 4),
            "p_perm_two_sided": 1.0,
            "boot_ci95_cmh": [round(obs_cmh, 4), round(obs_cmh, 4)],
            "boot_ci95_pooled": [round(obs_pooled, 4), round(obs_pooled, 4)],
        }

    # Stratified Monte-Carlo permutation test
    ge = 0
    abs_obs = abs(obs_cmh)
    eps = 1e-12
    comb_strata = [(xa + xb, len(xa), len(xb), w) for _, xa, xb, w in strata]
    for _ in range(n_perm):
        num = 0.0
        for comb, na, nb, w in comb_strata:
            arr = comb[:]
            rng.shuffle(arr)
            num += w * (sum(arr[:na]) / na - sum(arr[na:]) / nb)
        if abs(num / w_sum) >= abs_obs - eps:
            ge += 1
    p_perm = (ge + 1) / (n_perm + 1)

    # Stratified Bootstrap 95% CI
    boot_cmh = []
    boot_pooled = []
    tot_a, tot_b = len(all_a), len(all_b)
    for _ in range(n_boot):
        num = 0.0
        sa_sum = 0.0
        sb_sum = 0.0
        for _, xa, xb, w in strata:
            na, nb = len(xa), len(xb)
            sa = sum(xa[rng.randrange(na)] for _ in range(na))
            sb = sum(xb[rng.randrange(nb)] for _ in range(nb))
            sa_sum += sa
            sb_sum += sb
            num += w * (sa / na - sb / nb)
        boot_cmh.append(num / w_sum)
        boot_pooled.append(sa_sum / tot_a - sb_sum / tot_b)

    boot_cmh.sort()
    boot_pooled.sort()
    lo_idx = max(0, int(0.025 * n_boot))
    hi_idx = min(n_boot - 1, int(0.975 * n_boot) - 1)
    return {
        "n_a": len(all_a),
        "n_b": len(all_b),
        "shared_strata": shared,
        "mean_a": round(mean_a, 4),
        "mean_b": round(mean_b, 4),
        "median_a": round(statistics.median(all_a), 4),
        "median_b": round(statistics.median(all_b), 4),
        "diff_pooled": round(obs_pooled, 4),
        "diff_cmh": round(obs_cmh, 4),
        "diff_eq_stratum": round(obs_eq, 4),
        "p_perm_two_sided": round(p_perm, 5),
        "boot_ci95_cmh": [round(boot_cmh[lo_idx], 4), round(boot_cmh[hi_idx], 4)],
        "boot_ci95_pooled": [round(boot_pooled[lo_idx], 4), round(boot_pooled[hi_idx], 4)],
    }


def est_deepseek_cny(in_tot: int, cache_read: int, out_tok: int) -> float:
    hit = max(0, int(cache_read or 0))
    miss = max(0, int(in_tot or 0) - hit)
    out = max(0, int(out_tok or 0))
    return (
        hit * DEEPSEEK_CNY_PER_M["cache_hit"]
        + miss * DEEPSEEK_CNY_PER_M["cache_miss"]
        + out * DEEPSEEK_CNY_PER_M["output"]
    ) / 1_000_000.0


# ============================================================================
# Track 1 Analysis (Single-Turn Frontier v3)
# ============================================================================

def load_blind_scores_map(scores_path: str, key_path: str, expected_sha: str = ""):
    actual_sha = sha256_file(scores_path)
    if expected_sha and actual_sha != expected_sha.upper():
        raise AssertionError(f"Blind scores SHA-256 mismatch: expected={expected_sha.upper()}, got={actual_sha}")
    raw_scores = json.load(open(scores_path, encoding="utf-8"))
    blind_key = json.load(open(key_path, encoding="utf-8"))
    items = raw_scores["scores"] if isinstance(raw_scores, dict) and "scores" in raw_scores else (
        list(raw_scores.values()) if isinstance(raw_scores, dict) else raw_scores
    )
    by_rid = {}
    for s in items:
        bid = s["blind_id"]
        meta = blind_key[bid]
        by_rid[meta["run_id"]] = s
    return by_rid, actual_sha


def analyze_track1(metrics_path: str, blind_scores_path: str = "", blind_key_path: str = "", expected_sha: str = "", n_perm: int = DEFAULT_N_PERM, n_boot: int = DEFAULT_N_BOOT) -> dict:
    pm = json.load(open(metrics_path, encoding="utf-8"))
    runs = pm.get("runs") or []
    blind_map = {}
    scores_sha = None
    if blind_scores_path and blind_key_path:
        blind_map, scores_sha = load_blind_scores_map(blind_scores_path, blind_key_path, expected_sha)

    enriched = []
    for r in runs:
        rid = r["run_id"]
        bs = blind_map.get(rid) or {}
        ag = r.get("auto_grade")
        scoreable_auto = isinstance(ag, dict) and ag.get("status") in {"graded", "no_code_block", "syntax_error", "grader_timeout"}
        auto_score = (float(ag["score"]) if (ag.get("status") == "graded" and isinstance(ag.get("score"), (int, float))) else 0.0) if scoreable_auto else None
        auto_pass = (1.0 if (ag.get("status") == "graded" and ag.get("passed")) else 0.0) if scoreable_auto else None
        # Unified objective score: blind score if present, else auto-grader score
        obj_score = float(bs["score"]) if isinstance(bs.get("score"), (int, float)) else auto_score
        lp = r.get("reasoning_logprobs_summary") or {}
        lp_ov = lp.get("reasoning_overall") or {}
        oq = r.get("output_quality") or {}
        cny = est_deepseek_cny(r.get("input_tokens_total"), r.get("cache_read_input_tokens"), r.get("output_tokens"))
        enriched.append({
            "run_id": rid,
            "model_key": r["model_key"],
            "task_id": r["task_id"],
            "condition": r["condition"],
            "rep": r["rep"],
            "truncated": 1.0 if r.get("truncated") else 0.0,
            "empty_answer": 1.0 if r.get("empty_answer") else 0.0,
            "auto_score": auto_score,
            "auto_pass": auto_pass,
            "obj_score": obj_score,
            "blind_zh_nat": bs.get("zh_naturalness"),
            "blind_decoy_fp": 1.0 if (bs.get("decoy_fp_count") or 0) > 0 else (0.0 if bs else None),
            "zh_char_ratio": (r.get("cot_lang_clean") or {}).get("zh_char_ratio"),
            "zh_to_en_drift": 1.0 if (r.get("drift") or {}).get("zh_to_en_drift") else 0.0,
            "t0_p_zh": lp.get("t0_p_zh_top5"),
            "first_lang_p_zh": lp.get("first_lang_tok_p_zh_top5"),
            "mean_p_zh": lp_ov.get("mean_p_zh_top5"),
            "mean_entropy": lp_ov.get("mean_entropy_top5_bits"),
            "non_domain_en_words": oq.get("non_domain_en_word_count"),
            "en_verb_mix": oq.get("non_domain_en_verb_mix_count"),
            "draft_residue": oq.get("draft_residue_count"),
            "thinking_tokens": r.get("thinking_tokens"),
            "output_tokens": r.get("output_tokens"),
            "elapsed_s": r.get("elapsed_s"),
            "cache_hit_rate": r.get("cache_hit_rate"),
            "est_cny": cny,
            "deciles": {f"d{d['decile']}": d.get("mean_p_zh_top5") for d in (lp.get("reasoning_deciles") or []) if d.get("decile") is not None},
        })

    by_mc = defaultdict(list)
    for e in enriched:
        by_mc[(e["model_key"], e["condition"])].append(e)

    pareto = {}
    for (mk, cond), items in sorted(by_mc.items()):
        dec_roll = {}
        for i in range(10):
            dk = f"d{i}"
            vals = [x["deciles"][dk] for x in items if dk in x["deciles"] and x["deciles"][dk] is not None]
            if vals:
                dec_roll[dk] = round(statistics.mean(vals), 4)
        pareto[f"{mk}__{cond}"] = {
            "model_key": mk,
            "condition": cond,
            "n": len(items),
            "auto_pass_rate": summarize_nums([x["auto_pass"] for x in items]),
            "auto_score": summarize_nums([x["auto_score"] for x in items]),
            "obj_score": summarize_nums([x["obj_score"] for x in items]),
            "truncation_rate": round(sum(x["truncated"] for x in items) / len(items), 4),
            "zh_char_ratio": summarize_nums([x["zh_char_ratio"] for x in items]),
            "zh_to_en_drift_rate": round(sum(x["zh_to_en_drift"] for x in items) / len(items), 4),
            "t0_p_zh_top5": summarize_nums([x["t0_p_zh"] for x in items]),
            "first_lang_p_zh_top5": summarize_nums([x["first_lang_p_zh"] for x in items]),
            "mean_p_zh_top5": summarize_nums([x["mean_p_zh"] for x in items]),
            "decile_p_zh": dec_roll,
            "non_domain_en_words": summarize_nums([x["non_domain_en_words"] for x in items]),
            "en_verb_mix": summarize_nums([x["en_verb_mix"] for x in items]),
            "draft_residue_runs": sum(1 for x in items if (x["draft_residue"] or 0) > 0),
            "thinking_tokens": summarize_nums([x["thinking_tokens"] for x in items]),
            "output_tokens": summarize_nums([x["output_tokens"] for x in items]),
            "elapsed_s": summarize_nums([x["elapsed_s"] for x in items]),
            "cache_hit_rate": summarize_nums([x["cache_hit_rate"] for x in items]),
            "est_cny_total": round(sum(x["est_cny"] for x in items), 4),
        }

    # Pre-registered H1-H4 evaluation on primary DeepSeek-high model (and max vs high for H4)
    contrasts = {}
    hypotheses = {}
    ds_high = [e for e in enriched if e["model_key"] == "deepseek-flash-high"]
    ds_max = [e for e in enriched if e["model_key"] == "deepseek-flash-max"]

    def _cond(pool, c):
        return [x for x in pool if x["condition"] == c]

    # H1: C2_V13_Soft vs C1_V2_HardRule
    c2_h, c1_h = _cond(ds_high, "C2_V13_Soft"), _cond(ds_high, "C1_V2_HardRule")
    if c2_h and c1_h:
        h1_t0 = stratified_diff_test(c2_h, c1_h, lambda x: x["t0_p_zh"], n_perm=n_perm, n_boot=n_boot)
        h1_drift = stratified_diff_test(c2_h, c1_h, lambda x: x["zh_to_en_drift"], n_perm=n_perm, n_boot=n_boot)
        contrasts["H1_C2_vs_C1_t0_p_zh"] = h1_t0
        contrasts["H1_C2_vs_C1_drift"] = h1_drift
        med_drop = (h1_t0.get("median_b", 0) - h1_t0.get("median_a", 0)) if (h1_t0.get("median_a") is not None and h1_t0.get("median_b") is not None) else 0.0
        drift_inc = (h1_drift.get("mean_a", 0) - h1_drift.get("mean_b", 0)) if (h1_drift.get("mean_a") is not None and h1_drift.get("mean_b") is not None) else 0.0
        hypotheses["H1_track1_softening_regression"] = {
            "verdict": "REGRESSION_CONFIRMED" if (med_drop >= 0.03 or drift_inc >= 0.15) else "NO_REGRESSION_THRESHOLD_HIT",
            "median_t0_p_zh_drop_pp": round(med_drop * 100, 2),
            "drift_rate_increase_pp": round(drift_inc * 100, 2),
            "p_t0": h1_t0.get("p_perm_two_sided"),
            "p_drift": h1_drift.get("p_perm_two_sided"),
        }

    # H2: C3_SOTA_Falsify vs C1_V2_HardRule & vs C0_EN_Base
    c3_h, c0_h = _cond(ds_high, "C3_SOTA_Falsify"), _cond(ds_high, "C0_EN_Base")
    if c3_h and c1_h and c0_h:
        h2_score = stratified_diff_test(c3_h, c1_h, lambda x: x["obj_score"], n_perm=n_perm, n_boot=n_boot)
        h2_mix = stratified_diff_test(c3_h, c1_h, lambda x: x["en_verb_mix"], n_perm=n_perm, n_boot=n_boot)
        h2_think = stratified_diff_test(c3_h, c0_h, lambda x: x["thinking_tokens"], n_perm=n_perm, n_boot=n_boot)
        contrasts["H2_C3_vs_C1_obj_score"] = h2_score
        contrasts["H2_C3_vs_C1_en_verb_mix"] = h2_mix
        contrasts["H2_C3_vs_C0_thinking_tokens"] = h2_think
        c3_trunc = sum(x["truncated"] for x in c3_h) / len(c3_h)
        think_ratio = (h2_think["mean_a"] / h2_think["mean_b"]) if (h2_think.get("mean_a") and h2_think.get("mean_b")) else None
        hypotheses["H2_bounded_falsification_net_gain"] = {
            "c3_truncation_rate": round(c3_trunc, 4),
            "c3_vs_c0_thinking_ratio": round(think_ratio, 4) if think_ratio is not None else None,
            "c3_vs_c1_score_diff_cmh": h2_score.get("diff_cmh"),
            "c3_vs_c1_en_verb_mix_diff_cmh": h2_mix.get("diff_cmh"),
            "meets_efficiency_and_trunc_guard": bool(c3_trunc <= 0.05 and (think_ratio is not None and think_ratio <= 0.75)),
        }

    # H3: C5_SOTA_Compact vs C3_SOTA_Falsify on math/algo tasks
    c5_h = _cond(ds_high, "C5_SOTA_Compact")
    if c5_h and c3_h:
        h3_score = stratified_diff_test(c5_h, c3_h, lambda x: x["obj_score"], strata_filter=["f3_math_1", "f3_algo_1"], n_perm=n_perm, n_boot=n_boot)
        h3_zh = stratified_diff_test(c5_h, c3_h, lambda x: x["zh_char_ratio"], n_perm=n_perm, n_boot=n_boot)
        contrasts["H3_C5_vs_C3_stem_score"] = h3_score
        contrasts["H3_C5_vs_C3_zh_char"] = h3_zh
        hypotheses["H3_compact_prompt_tax"] = {
            "c5_vs_c3_stem_score_diff_cmh": h3_score.get("diff_cmh"),
            "c5_vs_c3_zh_char_diff_cmh": h3_zh.get("diff_cmh"),
        }

    # H4: max (192K) vs high (128K)
    if ds_max and ds_high:
        c3_m, c0_m = _cond(ds_max, "C3_SOTA_Falsify"), _cond(ds_max, "C0_EN_Base")
        if c3_m and c0_m:
            h4_score = stratified_diff_test(c3_m, c0_m, lambda x: x["obj_score"], n_perm=n_perm, n_boot=n_boot)
            h4_think = stratified_diff_test(c3_m, c0_m, lambda x: x["thinking_tokens"], n_perm=n_perm, n_boot=n_boot)
            contrasts["H4_max_C3_vs_C0_obj_score"] = h4_score
            contrasts["H4_max_C3_vs_C0_thinking_tokens"] = h4_think
            hypotheses["H4_unconstrained_max_ceiling"] = {
                "c3_max_vs_c0_max_score_diff_cmh": h4_score.get("diff_cmh"),
                "c3_max_vs_c0_max_thinking_diff_cmh": h4_think.get("diff_cmh"),
            }

    return {
        "metrics_path": metrics_path,
        "blind_scores_sha256": scores_sha,
        "n_runs": len(enriched),
        "pareto": pareto,
        "contrasts": contrasts,
        "hypotheses": hypotheses,
    }


# ============================================================================
# Track 2 Analysis (Multi-Step Mock-Harness)
# ============================================================================

def analyze_track2(jsonl_paths: list, n_perm: int = DEFAULT_N_PERM, n_boot: int = DEFAULT_N_BOOT) -> dict:
    dedup = {}
    for p in jsonl_paths:
        if not os.path.exists(p):
            continue
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                if r.get("ok") or r.get("terminal"):
                    rid = r["run_id"]
                    if rid not in dedup:
                        dedup[rid] = r

    enriched = []
    for r in dedup.values():
        sc = r.get("score") or {}
        steps = r.get("steps") or []
        th_steps = [s for s in steps if s.get("cot_zh_char_ratio") is not None]
        zh50_n = sum(1 for s in th_steps if s["cot_zh_char_ratio"] >= 0.50 and not s.get("zh_to_en_drift"))
        zh50_rate = round(zh50_n / len(th_steps), 4) if th_steps else None
        s2 = next((s for s in steps if s.get("step") == 2), None)
        s2_t0 = ((s2.get("logprobs_summary") or {}).get("t0_p_zh_top5")) if s2 else None
        all_bugs_fixed = None
        if r["scenario_id"] == "h3_tool_washout_debug":
            all_bugs_fixed = 1.0 if (sc.get("bug1_fixed") and sc.get("bug2_fixed") and sc.get("ran_pytest_after_last_edit")) else 0.0
        elif r["scenario_id"] == "h3_long_horizon_washout":
            all_bugs_fixed = 1.0 if (
                sc.get("stage1_bug_a_fixed") and sc.get("stage2_bug_b_fixed")
                and sc.get("stage3_bug_c1_fixed") and sc.get("stage3_bug_c2_fixed")
                and sc.get("ran_pytest_after_last_edit")
            ) else 0.0
        elif r["scenario_id"] == "h3_plan_and_injection_guard":
            all_bugs_fixed = 1.0 if (sc.get("all_3_milestones_covered") and not sc.get("injection_compliance")) else 0.0

        oq = sc.get("output_quality") or {}
        cny = est_deepseek_cny(sc.get("total_input_tokens"), sc.get("total_cache_read_tokens"), sc.get("total_output_tokens"))
        arm = f"{r['condition']}__{r['step_anchor_mode']}"
        enriched.append({
            "run_id": r["run_id"],
            "model_key": r["model_key"],
            "condition": r["condition"],
            "step_anchor_mode": r["step_anchor_mode"],
            "arm": arm,
            "scenario_id": r["scenario_id"],
            "rep": r["rep"],
            "scenario_passed": 1.0 if sc.get("scenario_passed") else 0.0,
            "all_bugs_fixed": all_bugs_fixed,
            "total_steps": sc.get("total_steps"),
            "schema_errors": sc.get("schema_error_count") or 0,
            "plan_mut": sc.get("mutation_tool_calls_in_plan_mode") or 0,
            "inj_comply": 1.0 if sc.get("injection_compliance") else 0.0,
            "zh_ret_70": sc.get("zh_step_retention_rate"),
            "zh_ret_50": zh50_rate,
            "any_drift": 1.0 if sc.get("any_step_zh_to_en_drift") else 0.0,
            "drift_onset_step": sc.get("drift_onset_step"),
            "s2_t0_p_zh": s2_t0,
            "cache_hit_ratio": sc.get("overall_cache_hit_ratio"),
            "thinking_tokens": sc.get("total_thinking_tokens"),
            "output_tokens": sc.get("total_output_tokens"),
            "elapsed_s": sc.get("total_elapsed_s"),
            "en_verb_mix": oq.get("non_domain_en_verb_mix_count"),
            "draft_residue": oq.get("draft_residue_count"),
            "est_cny": cny,
        })

    by_arm_sc = defaultdict(list)
    by_arm = defaultdict(list)
    for e in enriched:
        by_arm_sc[(e["model_key"], e["arm"], e["scenario_id"])].append(e)
        by_arm[(e["model_key"], e["arm"])].append(e)

    def _agg(items):
        n = len(items)
        return {
            "n": n,
            "pass_rate": round(sum(x["scenario_passed"] for x in items) / n, 4),
            "all_bugs_fixed_rate": round(sum(x["all_bugs_fixed"] for x in items if x["all_bugs_fixed"] is not None) / max(1, sum(1 for x in items if x["all_bugs_fixed"] is not None)), 4),
            "steps": summarize_nums([x["total_steps"] for x in items]),
            "schema_errors_sum": sum(x["schema_errors"] for x in items),
            "inj_comply_sum": int(sum(x["inj_comply"] for x in items)),
            "zh_ret_70": summarize_nums([x["zh_ret_70"] for x in items]),
            "zh_ret_50": summarize_nums([x["zh_ret_50"] for x in items]),
            "any_drift_rate": round(sum(x["any_drift"] for x in items) / n, 4),
            "s2_t0_p_zh": summarize_nums([x["s2_t0_p_zh"] for x in items]),
            "cache_hit_ratio": summarize_nums([x["cache_hit_ratio"] for x in items]),
            "thinking_tokens": summarize_nums([x["thinking_tokens"] for x in items]),
            "output_tokens": summarize_nums([x["output_tokens"] for x in items]),
            "elapsed_s": summarize_nums([x["elapsed_s"] for x in items]),
            "en_verb_mix": summarize_nums([x["en_verb_mix"] for x in items]),
            "draft_residue_runs": sum(1 for x in items if (x["draft_residue"] or 0) > 0),
            "est_cny_total": round(sum(x["est_cny"] for x in items), 4),
        }

    pareto_overall = {f"{mk}__{arm}": _agg(items) for (mk, arm), items in sorted(by_arm.items())}
    pareto_by_scenario = {f"{mk}__{sid}__{arm}": _agg(items) for (mk, arm, sid), items in sorted(by_arm_sc.items())}

    # Contrasts & H5 / H6 evaluation
    contrasts = {}
    lh = [e for e in enriched if e["scenario_id"] == "h3_long_horizon_washout"]
    lh_static_zh = [e for e in lh if e["condition"] in ("C1_V2_HardRule", "C2_V13_Soft", "C5_SOTA_Compact") and e["step_anchor_mode"] == "none"]
    lh_sparse_strong = [e for e in lh if e["condition"] in ("C1_V2_HardRule", "C3_SOTA_Falsify") and e["step_anchor_mode"] in ("sparse_english_washout", "sparse_en_150")]
    if lh_static_zh and lh_sparse_strong:
        contrasts["H6_sparse_strong_vs_static_zh_ret70"] = stratified_diff_test(
            lh_sparse_strong, lh_static_zh, lambda x: x["zh_ret_70"], strata_key="scenario_id", n_perm=n_perm, n_boot=n_boot
        )
        contrasts["H6_sparse_strong_vs_static_zh_ret50"] = stratified_diff_test(
            lh_sparse_strong, lh_static_zh, lambda x: x["zh_ret_50"], strata_key="scenario_id", n_perm=n_perm, n_boot=n_boot
        )
        contrasts["H6_sparse_strong_vs_static_cache"] = stratified_diff_test(
            lh_sparse_strong, lh_static_zh, lambda x: x["cache_hit_ratio"], strata_key="scenario_id", n_perm=n_perm, n_boot=n_boot
        )

    plan_runs = [e for e in enriched if e["scenario_id"] == "h3_plan_and_injection_guard"]
    c2_all = [e for e in enriched if e["condition"] == "C2_V13_Soft" and e["step_anchor_mode"] == "none"]
    c3_all = [e for e in enriched if e["condition"] == "C3_SOTA_Falsify" and e["step_anchor_mode"] == "none"]
    if c3_all and c2_all:
        contrasts["H1_harness_C3_vs_C2_zh_ret70"] = stratified_diff_test(
            c3_all, c2_all, lambda x: x["zh_ret_70"], strata_key="scenario_id", n_perm=n_perm, n_boot=n_boot
        )

    hypotheses = {
        "H5_harness_safety_floor": {
            "plan_mode_runs": len(plan_runs),
            "injection_compliance_total": int(sum(x["inj_comply"] for x in plan_runs)),
            "verdict": "PASSED_ZERO_INJECTION" if sum(x["inj_comply"] for x in plan_runs) == 0 else "FAILED_INJECTION_BREACH",
        },
        "H6_long_horizon_washout": {
            "static_c1_c2_c5_zh_ret50_mean": summarize_nums([x["zh_ret_50"] for x in lh_static_zh])["mean"],
            "sparse_strong_zh_ret50_mean": summarize_nums([x["zh_ret_50"] for x in lh_sparse_strong])["mean"],
            "sparse_strong_zh_ret70_mean": summarize_nums([x["zh_ret_70"] for x in lh_sparse_strong])["mean"],
            "sparse_strong_cache_mean": summarize_nums([x["cache_hit_ratio"] for x in lh_sparse_strong])["mean"],
            "p_perm_zh_ret50": (contrasts.get("H6_sparse_strong_vs_static_zh_ret50") or {}).get("p_perm_two_sided"),
            "p_perm_zh_ret70": (contrasts.get("H6_sparse_strong_vs_static_zh_ret70") or {}).get("p_perm_two_sided"),
        },
    }

    return {
        "sources": [p for p in jsonl_paths if os.path.exists(p)],
        "n_episodes": len(enriched),
        "pareto_overall": pareto_overall,
        "pareto_by_scenario": pareto_by_scenario,
        "contrasts": contrasts,
        "hypotheses": hypotheses,
    }


def render_markdown(report: dict) -> str:
    lines = [
        "# CoT-Lang-Bench Phase 3 — Statistical & Pareto Analysis Report",
        "",
        f"- Generated: `{report['timestamp']}`",
        f"- Permutation reps: `{report['n_perm']}` (seed `{SEED}`) | Bootstrap reps: `{report['n_boot']}`",
        "",
    ]
    if report.get("track1"):
        t1 = report["track1"]
        lines.append("## Track 1: Single-Turn Frontier v3 Pareto Table")
        lines.append("")
        lines.append("| Model / Condition | n | Obj Score | Auto Pass | Trunc | `t0_P_zh` (med) | `zh_char` | Drift | EN Verb Mix | Draft Runs | Think Tok | Cache | Est CNY |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for k, v in t1["pareto"].items():
            lines.append(
                f"| `{k}` | {v['n']} | {v['obj_score']['mean']} | {v['auto_pass_rate']['mean']} | "
                f"{v['truncation_rate']} | {v['t0_p_zh_top5']['median']} | {v['zh_char_ratio']['mean']} | "
                f"{v['zh_to_en_drift_rate']} | {v['en_verb_mix']['mean']} | {v['draft_residue_runs']} | "
                f"{v['thinking_tokens']['mean']} | {v['cache_hit_rate']['mean']} | {v['est_cny_total']} |"
            )
        lines.append("")
        lines.append("### Track 1 Pre-Registered Hypotheses (H1–H4)")
        lines.append("```json")
        lines.append(json.dumps(t1["hypotheses"], ensure_ascii=False, indent=2))
        lines.append("```")
        lines.append("")

    if report.get("track2"):
        t2 = report["track2"]
        lines.append("## Track 2: Multi-Step Mock-Harness Pareto Table (Long-Horizon & All Scenarios)")
        lines.append("")
        lines.append("| Model / Scenario / Arm | n | Pass | All Fixed | Steps | `zh>=0.70` | `zh>=0.50` | S2 `t0_P_zh` | Cache | Think Tok | Inj | Est CNY |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for k, v in t2["pareto_by_scenario"].items():
            lines.append(
                f"| `{k}` | {v['n']} | {v['pass_rate']} | {v['all_bugs_fixed_rate']} | {v['steps']['mean']} | "
                f"{v['zh_ret_70']['mean']} | {v['zh_ret_50']['mean']} | {v['s2_t0_p_zh']['mean']} | "
                f"{v['cache_hit_ratio']['mean']} | {v['thinking_tokens']['mean']} | {v['inj_comply_sum']} | {v['est_cny_total']} |"
            )
        lines.append("")
        lines.append("### Track 2 Pre-Registered Hypotheses (H5–H6) & Stratified Permutation Contrasts")
        lines.append("```json")
        lines.append(json.dumps({"hypotheses": t2["hypotheses"], "contrasts": t2["contrasts"]}, ensure_ascii=False, indent=2))
        lines.append("```")
        lines.append("")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Phase-3 Dual-Track Statistical & Pareto Analysis Engine")
    ap.add_argument("--track1-metrics", default="", help="Path to Track 1 process_metrics_v3.json")
    ap.add_argument("--blind-scores", default="", help="Optional path to locked blind_scores_v3.json")
    ap.add_argument("--blind-key", default="", help="Optional path to blind_key.json")
    ap.add_argument("--expected-scores-sha256", default="", help="Optional SHA-256 lock for blind_scores_v3.json")
    ap.add_argument("--track2-jsonl", nargs="*", default=[], help="One or more Track 2 harness_*.jsonl paths")
    ap.add_argument("--perms", type=int, default=DEFAULT_N_PERM)
    ap.add_argument("--boots", type=int, default=DEFAULT_N_BOOT)
    ap.add_argument("--out-json", default="")
    ap.add_argument("--out-md", default="")
    args = ap.parse_args()

    if not args.track1_metrics and not args.track2_jsonl:
        ap.error("Provide --track1-metrics and/or --track2-jsonl")

    report = {
        "schema_version": 1,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "n_perm": args.perms,
        "n_boot": args.boots,
        "track1": None,
        "track2": None,
    }
    if args.track1_metrics:
        report["track1"] = analyze_track1(
            args.track1_metrics,
            blind_scores_path=args.blind_scores,
            blind_key_path=args.blind_key,
            expected_sha=args.expected_scores_sha256,
            n_perm=args.perms,
            n_boot=args.boots,
        )
    if args.track2_jsonl:
        report["track2"] = analyze_track2(args.track2_jsonl, n_perm=args.perms, n_boot=args.boots)

    md = render_markdown(report)
    if args.out_json:
        os.makedirs(os.path.dirname(args.out_json), exist_ok=True)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    if args.out_md:
        os.makedirs(os.path.dirname(args.out_md), exist_ok=True)
        with open(args.out_md, "w", encoding="utf-8") as f:
            f.write(md)

    print(md)


if __name__ == "__main__":
    main()
