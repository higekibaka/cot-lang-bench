#!/usr/bin/env python3
"""
CoT-Lang-Bench v5 Gold-Standard Task-Level Statistical & Pareto Analyzer (`analysis/stats_v5.py`).

Ports v4's task-level clustered statistical engine to CoT-Lang-Bench v5:
  - Tracks: `("math", "code", "audit")`
  - Conditions: `V5_ZH_Protocol` vs `V5_EN_Protocol` (DeepSeek) and
                `V5_ZH_Protocol_MM` vs `V5_EN_Protocol_MM` (MiniMax), Protocol `v2.2` (64 lines).

Mandatory Output Suite (JSON + Markdown):
  1. Report 1 — ITT (assigned `condition`) vs As-Treated (realized `dominant_cot_lang`)
     Side-by-Side Table: reports early-drift rate, realized language distribution, and prevents
     English-drifted runs from contaminating the Chinese arm.
  2. Report 2 — Full ITT vs Strict Non-Truncated Only (`is_truncated == False`) Dual-Scope Table:
     split by track (`math` / `code` / `audit`) and `ALL`, flagging differential truncation bias.
  3. Report 3 — Strict Task-Level Clustered Statistical Inference & Co-Primary Endpoint:
     - Aggregates reps to the independent `task_id` cluster level first (eliminating pseudo-replication).
     - Paired sign-flip permutation test: exact 2^K enumeration when K <= 14, else 10,000 Monte-Carlo
       sign flips (fixed seed 20261207).
     - Task-Level Cluster Bootstrap 95% CI (10,000 resamples of K task clusters).
     - Co-Primary Endpoint A (Quality Non-Inferiority) & Endpoint B (Matched-Quality Net Compression).
  4. Report 4 — Single-Factor Language Effect vs Within-Arm Natural Bifurcation Sensitivity Check.
  5. Report 5 — "Quality x Thinking Volume" Pareto Four-Quadrant Per-Task / Per-Track Diagnostic
     Table + plot-ready `pareto_coordinates` JSON + v5 Hypothesis Verdicts (H1~H3 + v5 Frontier
     Difficulty Discrimination Window & Code Telemetry check).
  6. Report 6 — Pre-Registered Density Subgroup (`cjk_dense` vs `symbol_dense`) & As-Treated ZH
     Compliance Bifurcation (ITT vs Pure-ZH vs Token-0/Early-Drifted-EN with Task-Level exact
     permutation p-values & Pareto Q1..Q4 counts per subgroup and per model).

Built-in `--self-test` verifies all 6 report sections, exact analytical p-value matching, cluster-size
invariance against pseudo-replication, Pareto quadrant / Co-Primary Endpoint math on a 30-task
synthetic v5 dataset, and Report 6 on a synthetic 24-task balanced (`12 cjk_dense` / `12 symbol_dense`)
formal dataset.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SEED = 20261207
DEFAULT_N_PERM = 10000
DEFAULT_N_BOOT = 10000
EXACT_PERM_MAX_K = 14

TRACK_ORDER = ("math", "code", "audit")
DENSITY_GROUP_ORDER = ("cjk_dense", "symbol_dense")
DEFAULT_FORMAL_TASKS_PATH = Path(__file__).resolve().parent.parent / "benchmarks" / "v5" / "tasks_v5_formal.json"

# Default ZH-vs-EN paired conditions for v5 (Protocol v2.2)
DEFAULT_CONDITION_PAIRS = (
    ("V5_ZH_Protocol", "V5_EN_Protocol"),
    ("V5_ZH_Protocol_MM", "V5_EN_Protocol_MM"),
)

# Pre-registered Co-Primary Non-Inferiority Margins (ZH - EN)
NI_SCORE_PRIMARY = -0.30   # points on 0~10 scale
NI_PASS_PRIMARY = -0.030   # -3.0 percentage points
NI_SCORE_STRICT = -0.10    # strict reference line: -0.10 / 10
NI_PASS_STRICT = -0.010    # strict reference line: -1.0 pp
MATCHED_SCORE_TOL = 0.10   # |Δscore| <= 0.10 defines matched-quality pair

# Frontier baseline EN discrimination window
FRONTIER_EN_PASS_LOW = 0.30
FRONTIER_EN_PASS_HIGH = 0.65

PRIMARY_METRICS: list[tuple[str, str, Callable[[dict[str, Any]], float | None]]] = [
    ("score", "自动得分 (0～10)", lambda r: _to_float(r.get("score"))),
    ("passed", "通过率 Pass@1", lambda r: (1.0 if r.get("passed") is True else (0.0 if r.get("passed") is False else None))),
    ("thinking_tokens", "思考 Token", lambda r: _to_float(r.get("thinking_tokens"))),
    ("thinking_utf8_bytes", "思考 UTF-8 字节", lambda r: _get_thinking_bytes(r)),
    ("mean_entropy_bits", "Top-5 香农熵 (bits)", lambda r: _to_float(r.get("mean_entropy_bits"))),
    ("d0_entropy_bits", "首十分位熵 d0 (bits)", lambda r: _to_float((r.get("decile_entropy") or {}).get("d0"))),
    ("elapsed_s", "耗时 (s)", lambda r: _to_float(r.get("elapsed_s"))),
    ("cot_code_share", "CoT 代码块占比", lambda r: _to_float(r.get("cot_code_share"))),
    ("cot_draft_rewrites", "CoT 草稿重写次数", lambda r: _to_float(r.get("cot_draft_rewrites"))),
    ("t0_p_zh", "首词中文概率 t0_p_zh", lambda r: _to_float(r.get("t0_p_zh"))),
    ("chosen_nll", "Chosen NLL", lambda r: _to_float(r.get("chosen_nll"))),
]


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fv = float(val)
        return None if math.isnan(fv) or math.isinf(fv) else fv
    except (TypeError, ValueError):
        return None


def _get_thinking_bytes(rec: dict[str, Any]) -> float | None:
    tb = _to_float(rec.get("thinking_utf8_bytes"))
    if tb is not None:
        return tb
    th = rec.get("thinking")
    if isinstance(th, str):
        return float(len(th.encode("utf-8")))
    return None


def summarize_nums(vals: list[Any]) -> dict[str, Any]:
    xs = [float(x) for x in vals if x is not None and not isinstance(x, bool) and not math.isnan(float(x))]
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


def load_v5_records(jsonl_paths: list[str | Path]) -> list[dict[str, Any]]:
    """
    Load one or more v5 JSONL files with Zero-Survivorship deduplication:
    keep first `ok=True` or `terminal=True` record per (model_key, task_id, condition, rep).
    """
    dedup: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for p in jsonl_paths:
        path = Path(p)
        if not path.exists():
            raise FileNotFoundError(f"JSONL not found: {path}")
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                if not (rec.get("ok") or rec.get("terminal")):
                    continue
                key = (
                    str(rec.get("model_key") or ""),
                    str(rec.get("task_id") or ""),
                    str(rec.get("condition") or ""),
                    int(rec.get("rep") or 0),
                )
                if key not in dedup:
                    dedup[key] = rec
    return list(dedup.values())


def infer_cot_target(condition: str, rec_target: str | None = None) -> str | None:
    if rec_target in ("zh", "en"):
        return rec_target
    cu = (condition or "").upper()
    if "_ZH_" in cu or cu.endswith("_ZH"):
        return "zh"
    if "_EN_" in cu or cu.endswith("_EN"):
        return "en"
    return None


def _summarize_group(items: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(items)
    if n == 0:
        return {"n": 0}
    dom_counts = Counter(str(r.get("dominant_cot_lang") or "none") for r in items)
    trunc_n = sum(1 for r in items if r.get("is_truncated") is True)
    empty_n = sum(1 for r in items if r.get("is_empty_answer") is True)
    any_drift_n = sum(1 for r in items if r.get("early_drift_pos") is not None or r.get("any_drift") is True)
    early_drift_n = sum(
        1 for r in items
        if isinstance(r.get("early_drift_pos"), (int, float)) and float(r["early_drift_pos"]) < 0.50
    )

    targets = {infer_cot_target(str(r.get("condition") or ""), r.get("cot_target")) for r in items}
    targets.discard(None)
    compliance_rate = None
    if len(targets) == 1:
        tgt = next(iter(targets))
        compliance_rate = round(dom_counts.get(tgt, 0) / n, 4)

    return {
        "n": n,
        "n_tasks": len({r["task_id"] for r in items}),
        "trunc_count": trunc_n,
        "trunc_rate": round(trunc_n / n, 4),
        "empty_answer_count": empty_n,
        "empty_answer_rate": round(empty_n / n, 4),
        "any_drift_count": any_drift_n,
        "any_drift_rate": round(any_drift_n / n, 4),
        "early_drift_count": early_drift_n,
        "early_drift_rate": round(early_drift_n / n, 4),
        "dominant_lang_dist": {k: dom_counts.get(k, 0) for k in ("zh", "en", "mixed", "none")},
        "lang_compliance_rate": compliance_rate,
        "score": summarize_nums([_to_float(r.get("score")) for r in items]),
        "pass_rate": summarize_nums([
            1.0 if r.get("passed") is True else (0.0 if r.get("passed") is False else None) for r in items
        ]),
        "thinking_tokens": summarize_nums([_to_float(r.get("thinking_tokens")) for r in items]),
        "thinking_utf8_bytes": summarize_nums([_get_thinking_bytes(r) for r in items]),
        "mean_entropy_bits": summarize_nums([_to_float(r.get("mean_entropy_bits")) for r in items]),
        "chosen_nll": summarize_nums([_to_float(r.get("chosen_nll")) for r in items]),
        "t0_p_zh": summarize_nums([_to_float(r.get("t0_p_zh")) for r in items]),
        "elapsed_s": summarize_nums([_to_float(r.get("elapsed_s")) for r in items]),
        "cot_code_share": summarize_nums([_to_float(r.get("cot_code_share")) for r in items]),
        "cot_draft_rewrites": summarize_nums([_to_float(r.get("cot_draft_rewrites")) for r in items]),
        "answer_zh_clean": summarize_nums([_to_float(r.get("answer_zh_clean")) for r in items]),
    }


# ---------------------------------------------------------------------------
# Core Engine: Task-Level Paired Sign-Flip Permutation + Cluster Bootstrap
# ---------------------------------------------------------------------------


def task_level_paired_test(
    records_a: list[dict[str, Any]],
    records_b: list[dict[str, Any]],
    metric_fn: Callable[[dict[str, Any]], float | None],
    allowed_task_ids: set[str] | None = None,
    seed: int = SEED,
    n_perm: int = DEFAULT_N_PERM,
    n_boot: int = DEFAULT_N_BOOT,
) -> dict[str, Any]:
    """
    Strict Task-Level Clustered Paired Test for Arm A - Arm B:
      1. Aggregate metric_fn to the independent `task_id` level first.
      2. Sign-flip permutation test on {d_1, ..., d_K}:
         - Exact exhaustive 2^K enumeration when K <= 14;
         - Monte-Carlo (n_perm=10,000, fixed seed) when K > 14.
      3. Task-Level Cluster Bootstrap 95% CI (n_boot=10,000).
    """
    by_task_a: dict[str, list[float]] = defaultdict(list)
    by_task_b: dict[str, list[float]] = defaultdict(list)

    for r in records_a:
        tid = str(r["task_id"])
        if allowed_task_ids is not None and tid not in allowed_task_ids:
            continue
        v = metric_fn(r)
        if v is not None:
            by_task_a[tid].append(float(v))
    for r in records_b:
        tid = str(r["task_id"])
        if allowed_task_ids is not None and tid not in allowed_task_ids:
            continue
        v = metric_fn(r)
        if v is not None:
            by_task_b[tid].append(float(v))

    shared_tasks = sorted(set(by_task_a.keys()) & set(by_task_b.keys()))
    k = len(shared_tasks)
    if k == 0:
        return {
            "k_tasks": 0,
            "n_runs_a": 0,
            "n_runs_b": 0,
            "error": "no_paired_tasks",
        }

    means_a = [sum(by_task_a[t]) / len(by_task_a[t]) for t in shared_tasks]
    means_b = [sum(by_task_b[t]) / len(by_task_b[t]) for t in shared_tasks]
    diffs = [a - b for a, b in zip(means_a, means_b)]

    n_runs_a = sum(len(by_task_a[t]) for t in shared_tasks)
    n_runs_b = sum(len(by_task_b[t]) for t in shared_tasks)
    mean_a = sum(means_a) / k
    mean_b = sum(means_b) / k
    obs_diff = sum(diffs) / k
    rel_pct = ((obs_diff / abs(mean_b)) * 100.0) if abs(mean_b) > 1e-12 else None

    eps = 1e-12
    if all(abs(d) <= eps for d in diffs):
        return {
            "k_tasks": k,
            "n_runs_a": n_runs_a,
            "n_runs_b": n_runs_b,
            "mean_a": round(mean_a, 4),
            "mean_b": round(mean_b, 4),
            "median_diff": 0.0,
            "diff_mean": 0.0,
            "rel_pct": 0.0 if rel_pct is not None else None,
            "perm_method": "exact" if k <= EXACT_PERM_MAX_K else "monte_carlo",
            "perm_count": (1 << k) if k <= EXACT_PERM_MAX_K else n_perm,
            "p_two_sided": 1.0,
            "boot_ci95_diff": [0.0, 0.0],
            "boot_ci95_rel_pct": [0.0, 0.0] if rel_pct is not None else None,
            "task_ids": shared_tasks,
        }

    abs_obs = abs(obs_diff)
    if k <= EXACT_PERM_MAX_K:
        total_perms = 1 << k
        ge = 0
        for mask in range(total_perms):
            s = 0.0
            for i in range(k):
                s += diffs[i] if ((mask >> i) & 1) else -diffs[i]
            if abs(s / k) >= abs_obs - eps:
                ge += 1
        p_two = ge / total_perms
        perm_method = "exact"
        perm_count = total_perms
    else:
        rng_p = random.Random(seed)
        ge = 0
        for _ in range(n_perm):
            s = 0.0
            for d in diffs:
                s += d if rng_p.getrandbits(1) else -d
            if abs(s / k) >= abs_obs - eps:
                ge += 1
        p_two = (ge + 1) / (n_perm + 1)
        perm_method = "monte_carlo"
        perm_count = n_perm

    rng_b = random.Random(seed + 101)
    boot_diffs: list[float] = []
    boot_rels: list[float] = []
    for _ in range(n_boot):
        sa = 0.0
        sb = 0.0
        for _ in range(k):
            idx = rng_b.randrange(k)
            sa += means_a[idx]
            sb += means_b[idx]
        ma_b = sa / k
        mb_b = sb / k
        db = ma_b - mb_b
        boot_diffs.append(db)
        if abs(mb_b) > 1e-12:
            boot_rels.append((db / abs(mb_b)) * 100.0)

    boot_diffs.sort()
    lo_i = max(0, int(0.025 * len(boot_diffs)))
    hi_i = min(len(boot_diffs) - 1, int(0.975 * len(boot_diffs)) - 1)
    ci_diff = [round(boot_diffs[lo_i], 4), round(boot_diffs[hi_i], 4)]

    ci_rel = None
    if len(boot_rels) >= max(10, int(0.95 * n_boot)):
        boot_rels.sort()
        r_lo = max(0, int(0.025 * len(boot_rels)))
        r_hi = min(len(boot_rels) - 1, int(0.975 * len(boot_rels)) - 1)
        ci_rel = [round(boot_rels[r_lo], 2), round(boot_rels[r_hi], 2)]

    return {
        "k_tasks": k,
        "n_runs_a": n_runs_a,
        "n_runs_b": n_runs_b,
        "mean_a": round(mean_a, 4),
        "mean_b": round(mean_b, 4),
        "median_diff": round(statistics.median(diffs), 4),
        "diff_mean": round(obs_diff, 4),
        "rel_pct": round(rel_pct, 2) if rel_pct is not None else None,
        "perm_method": perm_method,
        "perm_count": perm_count,
        "p_two_sided": round(p_two, 5),
        "boot_ci95_diff": ci_diff,
        "boot_ci95_rel_pct": ci_rel,
        "task_ids": shared_tasks,
    }


def detect_condition_pairs(
    records: list[dict[str, Any]],
    zh_override: str = "",
    en_override: str = "",
) -> dict[str, tuple[str, str]]:
    """Map each model_key to its paired (zh_condition, en_condition)."""
    by_model: dict[str, set[str]] = defaultdict(set)
    for r in records:
        by_model[str(r["model_key"])].add(str(r["condition"]))

    pairs: dict[str, tuple[str, str]] = {}
    for mk, conds in sorted(by_model.items()):
        if zh_override and en_override and zh_override in conds and en_override in conds:
            pairs[mk] = (zh_override, en_override)
            continue
        matched = None
        for zh_c, en_c in DEFAULT_CONDITION_PAIRS:
            if zh_c in conds and en_c in conds:
                matched = (zh_c, en_c)
                break
        if matched is None:
            zh_cands = sorted(c for c in conds if infer_cot_target(c) == "zh")
            en_cands = sorted(c for c in conds if infer_cot_target(c) == "en")
            if zh_cands and en_cands:
                matched = (zh_cands[0], en_cands[0])
        if matched is not None:
            pairs[mk] = matched
    return pairs


# ---------------------------------------------------------------------------
# Report Builders (1..5)
# ---------------------------------------------------------------------------


def build_report_1_itt_vs_as_treated(records: list[dict[str, Any]]) -> dict[str, Any]:
    by_itt: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    by_at: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        mk = str(r["model_key"])
        by_itt[(mk, str(r["condition"]))].append(r)
        by_at[(mk, str(r.get("dominant_cot_lang") or "none"))].append(r)

    itt_table = {f"{mk}__{cond}": {"model_key": mk, "condition": cond, **_summarize_group(items)}
                 for (mk, cond), items in sorted(by_itt.items())}
    as_treated_table = {f"{mk}__dom_{lang}": {"model_key": mk, "dominant_cot_lang": lang, **_summarize_group(items)}
                        for (mk, lang), items in sorted(by_at.items())}
    return {"itt": itt_table, "as_treated": as_treated_table}


def build_report_2_dual_scope(
    records: list[dict[str, Any]],
    pairs: dict[str, tuple[str, str]],
) -> dict[str, Any]:
    """Full ITT vs Strict Non-Truncated Only split by track (math/code/audit/ALL)."""
    out: dict[str, Any] = {}
    tracks_present = [t for t in TRACK_ORDER if any(r.get("track") == t for r in records)]
    other_tracks = sorted({str(r.get("track")) for r in records if str(r.get("track")) not in TRACK_ORDER})
    all_track_buckets = tracks_present + other_tracks + ["ALL"]

    for mk, (zh_c, en_c) in pairs.items():
        m_recs = [r for r in records if r["model_key"] == mk]
        rows: dict[str, Any] = {}
        for trk in all_track_buckets:
            sub = m_recs if trk == "ALL" else [r for r in m_recs if r.get("track") == trk]
            zh_itt = [r for r in sub if r["condition"] == zh_c]
            en_itt = [r for r in sub if r["condition"] == en_c]
            zh_nt = [r for r in zh_itt if not r.get("is_truncated")]
            en_nt = [r for r in en_itt if not r.get("is_truncated")]

            s_zh_itt, s_en_itt = _summarize_group(zh_itt), _summarize_group(en_itt)
            s_zh_nt, s_en_nt = _summarize_group(zh_nt), _summarize_group(en_nt)

            def _pct(a_sum: dict[str, Any], b_sum: dict[str, Any], field: str) -> float | None:
                va = (a_sum.get(field) or {}).get("mean")
                vb = (b_sum.get(field) or {}).get("mean")
                if va is None or vb is None or abs(vb) < 1e-12:
                    return None
                return round(((va - vb) / abs(vb)) * 100.0, 2)

            trunc_gap = abs((s_zh_itt.get("trunc_rate") or 0.0) - (s_en_itt.get("trunc_rate") or 0.0))
            rows[trk] = {
                "itt": {
                    "zh": s_zh_itt,
                    "en": s_en_itt,
                    "delta_score": (
                        round(s_zh_itt["score"]["mean"] - s_en_itt["score"]["mean"], 4)
                        if (s_zh_itt.get("score", {}).get("mean") is not None and s_en_itt.get("score", {}).get("mean") is not None)
                        else None
                    ),
                    "delta_think_tok_pct": _pct(s_zh_itt, s_en_itt, "thinking_tokens"),
                    "delta_utf8_pct": _pct(s_zh_itt, s_en_itt, "thinking_utf8_bytes"),
                    "delta_entropy_bits": (
                        round(s_zh_itt["mean_entropy_bits"]["mean"] - s_en_itt["mean_entropy_bits"]["mean"], 4)
                        if (s_zh_itt.get("mean_entropy_bits", {}).get("mean") is not None and s_en_itt.get("mean_entropy_bits", {}).get("mean") is not None)
                        else None
                    ),
                },
                "non_truncated": {
                    "zh": s_zh_nt,
                    "en": s_en_nt,
                    "delta_score": (
                        round(s_zh_nt["score"]["mean"] - s_en_nt["score"]["mean"], 4)
                        if (s_zh_nt.get("score", {}).get("mean") is not None and s_en_nt.get("score", {}).get("mean") is not None)
                        else None
                    ),
                    "delta_think_tok_pct": _pct(s_zh_nt, s_en_nt, "thinking_tokens"),
                    "delta_utf8_pct": _pct(s_zh_nt, s_en_nt, "thinking_utf8_bytes"),
                    "delta_entropy_bits": (
                        round(s_zh_nt["mean_entropy_bits"]["mean"] - s_en_nt["mean_entropy_bits"]["mean"], 4)
                        if (s_zh_nt.get("mean_entropy_bits", {}).get("mean") is not None and s_en_nt.get("mean_entropy_bits", {}).get("mean") is not None)
                        else None
                    ),
                },
                "truncation_asymmetry_flag": bool(trunc_gap >= 0.05),
                "truncation_rate_gap_pp": round(trunc_gap * 100.0, 2),
            }
        out[mk] = {"zh_condition": zh_c, "en_condition": en_c, "by_track": rows}
    return out


def _classify_pareto_quadrant(delta_score: float | None, delta_tok: float | None) -> str:
    if delta_score is None or delta_tok is None:
        return "UNPAIRED"
    if delta_score >= -MATCHED_SCORE_TOL and delta_tok < 0:
        return "Q1_PARETO_DOMINANT"
    if delta_score < -MATCHED_SCORE_TOL and delta_tok < 0:
        return "Q2_SHORTER_BUT_QUALITY_LOSS"
    if delta_score >= -MATCHED_SCORE_TOL and delta_tok >= 0:
        return "Q3_SAME_OR_BETTER_BUT_LONGER"
    return "Q4_LONGER_AND_QUALITY_LOSS"


def build_report_3_and_5_task_level_and_pareto(
    records: list[dict[str, Any]],
    pairs: dict[str, tuple[str, str]],
    n_perm: int = DEFAULT_N_PERM,
    n_boot: int = DEFAULT_N_BOOT,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    report3: dict[str, Any] = {}
    pareto_report: dict[str, Any] = {}
    hypotheses: dict[str, Any] = {}

    for mk, (zh_c, en_c) in pairs.items():
        m_recs = [r for r in records if r["model_key"] == mk]
        zh_all = [r for r in m_recs if r["condition"] == zh_c]
        en_all = [r for r in m_recs if r["condition"] == en_c]
        zh_nt = [r for r in zh_all if not r.get("is_truncated")]
        en_nt = [r for r in en_all if not r.get("is_truncated")]

        tests_itt: dict[str, Any] = {}
        tests_nt: dict[str, Any] = {}
        for idx_m, (m_key, m_label, m_fn) in enumerate(PRIMARY_METRICS):
            tests_itt[m_key] = {
                "label": m_label,
                **task_level_paired_test(zh_all, en_all, m_fn, seed=SEED + idx_m * 17, n_perm=n_perm, n_boot=n_boot),
            }
            tests_nt[m_key] = {
                "label": m_label,
                **task_level_paired_test(zh_nt, en_nt, m_fn, seed=SEED + 500 + idx_m * 17, n_perm=n_perm, n_boot=n_boot),
            }

        by_track_nt: dict[str, Any] = {}
        tracks = [t for t in TRACK_ORDER if any(r.get("track") == t for r in m_recs)]
        for trk in tracks:
            z_t = [r for r in zh_nt if r.get("track") == trk]
            e_t = [r for r in en_nt if r.get("track") == trk]
            by_track_nt[trk] = {
                m_key: task_level_paired_test(z_t, e_t, m_fn, seed=SEED + 1000, n_perm=n_perm, n_boot=n_boot)
                for m_key, _, m_fn in PRIMARY_METRICS[:8]
            }

        task_meta: dict[str, str] = {}
        for r in m_recs:
            task_meta[str(r["task_id"])] = str(r.get("track") or "unknown")

        per_task_coords: list[dict[str, Any]] = []
        matched_quality_ids: set[str] = set()
        both_passed_ids: set[str] = set()
        quad_nt_by_track: dict[str, dict[str, list[str]]] = defaultdict(
            lambda: {q: [] for q in (
                "Q1_PARETO_DOMINANT",
                "Q2_SHORTER_BUT_QUALITY_LOSS",
                "Q3_SAME_OR_BETTER_BUT_LONGER",
                "Q4_LONGER_AND_QUALITY_LOSS",
                "UNPAIRED",
            )}
        )
        quad_itt_by_track: dict[str, dict[str, list[str]]] = defaultdict(
            lambda: {q: [] for q in (
                "Q1_PARETO_DOMINANT",
                "Q2_SHORTER_BUT_QUALITY_LOSS",
                "Q3_SAME_OR_BETTER_BUT_LONGER",
                "Q4_LONGER_AND_QUALITY_LOSS",
                "UNPAIRED",
            )}
        )

        def _task_agg(sub: list[dict[str, Any]]) -> dict[str, Any]:
            if not sub:
                return {
                    "n": 0, "mean_thinking_tokens": None, "mean_utf8_bytes": None,
                    "mean_score": None, "pass_rate": None, "truncation_rate": None, "mean_elapsed_s": None,
                }
            sc_s = summarize_nums([_to_float(x.get("score")) for x in sub])["mean"]
            pr_s = summarize_nums([
                1.0 if x.get("passed") is True else (0.0 if x.get("passed") is False else None) for x in sub
            ])["mean"]
            th_s = summarize_nums([_to_float(x.get("thinking_tokens")) for x in sub])["mean"]
            by_s = summarize_nums([_get_thinking_bytes(x) for x in sub])["mean"]
            el_s = summarize_nums([_to_float(x.get("elapsed_s")) for x in sub])["mean"]
            tr_r = round(sum(1 for x in sub if x.get("is_truncated") is True) / len(sub), 4)
            return {
                "n": len(sub),
                "mean_thinking_tokens": th_s,
                "mean_utf8_bytes": by_s,
                "mean_score": sc_s,
                "pass_rate": pr_s,
                "truncation_rate": tr_r,
                "mean_elapsed_s": el_s,
            }

        for tid in sorted(task_meta.keys()):
            trk = task_meta[tid]
            z_itt_t = [r for r in zh_all if r["task_id"] == tid]
            e_itt_t = [r for r in en_all if r["task_id"] == tid]
            z_nt_t = [r for r in zh_nt if r["task_id"] == tid]
            e_nt_t = [r for r in en_nt if r["task_id"] == tid]

            ag_z_itt, ag_e_itt = _task_agg(z_itt_t), _task_agg(e_itt_t)
            ag_z_nt, ag_e_nt = _task_agg(z_nt_t), _task_agg(e_nt_t)

            d_sc_nt = (
                round(ag_z_nt["mean_score"] - ag_e_nt["mean_score"], 4)
                if (ag_z_nt["mean_score"] is not None and ag_e_nt["mean_score"] is not None) else None
            )
            d_tok_nt = (
                round(ag_z_nt["mean_thinking_tokens"] - ag_e_nt["mean_thinking_tokens"], 2)
                if (ag_z_nt["mean_thinking_tokens"] is not None and ag_e_nt["mean_thinking_tokens"] is not None) else None
            )
            d_tok_nt_pct = (
                round((d_tok_nt / ag_e_nt["mean_thinking_tokens"]) * 100.0, 2)
                if (d_tok_nt is not None and ag_e_nt["mean_thinking_tokens"] and ag_e_nt["mean_thinking_tokens"] > 0)
                else None
            )

            d_sc_itt = (
                round(ag_z_itt["mean_score"] - ag_e_itt["mean_score"], 4)
                if (ag_z_itt["mean_score"] is not None and ag_e_itt["mean_score"] is not None) else None
            )
            d_tok_itt = (
                round(ag_z_itt["mean_thinking_tokens"] - ag_e_itt["mean_thinking_tokens"], 2)
                if (ag_z_itt["mean_thinking_tokens"] is not None and ag_e_itt["mean_thinking_tokens"] is not None) else None
            )

            q_nt = _classify_pareto_quadrant(d_sc_nt, d_tok_nt)
            q_itt = _classify_pareto_quadrant(d_sc_itt, d_tok_itt)
            quad_nt_by_track[trk][q_nt].append(tid)
            quad_nt_by_track["ALL"][q_nt].append(tid)
            quad_itt_by_track[trk][q_itt].append(tid)
            quad_itt_by_track["ALL"][q_itt].append(tid)

            is_both_passed = bool(
                ag_z_nt["pass_rate"] is not None and ag_e_nt["pass_rate"] is not None
                and ag_z_nt["pass_rate"] >= 0.999 and ag_e_nt["pass_rate"] >= 0.999
            )
            is_matched_quality = bool(
                is_both_passed or (d_sc_nt is not None and abs(d_sc_nt) <= MATCHED_SCORE_TOL)
            )
            if is_both_passed:
                both_passed_ids.add(tid)
            if is_matched_quality:
                matched_quality_ids.add(tid)

            per_task_coords.append({
                "task_id": tid,
                "track": trk,
                "en_itt": ag_e_itt,
                "zh_itt": ag_z_itt,
                "en_nt": ag_e_nt,
                "zh_nt": ag_z_nt,
                "delta_score_nt": d_sc_nt,
                "delta_thinking_tokens_nt": d_tok_nt,
                "delta_thinking_pct_nt": d_tok_nt_pct,
                "quadrant_nt": q_nt,
                "quadrant_itt": q_itt,
                "is_both_passed_nt": is_both_passed,
                "is_matched_quality_nt": is_matched_quality,
            })

        sc_nt = tests_nt["score"]
        pr_nt = tests_nt["passed"]
        sc_ci_lo = (sc_nt.get("boot_ci95_diff") or [None, None])[0]
        pr_ci_lo = (pr_nt.get("boot_ci95_diff") or [None, None])[0]

        ni_score_primary_pass = bool(sc_ci_lo is not None and sc_ci_lo >= NI_SCORE_PRIMARY)
        ni_pass_primary_pass = bool(pr_ci_lo is not None and pr_ci_lo >= NI_PASS_PRIMARY)
        ni_score_strict_pass = bool(sc_ci_lo is not None and sc_ci_lo >= NI_SCORE_STRICT)
        ni_pass_strict_pass = bool(pr_ci_lo is not None and pr_ci_lo >= NI_PASS_STRICT)

        matched_compression = {
            "matched_quality_task_count": len(matched_quality_ids),
            "matched_quality_task_ids": sorted(matched_quality_ids),
            "both_passed_task_count": len(both_passed_ids),
            "both_passed_task_ids": sorted(both_passed_ids),
            "matched_quality_tests": {
                "thinking_tokens": task_level_paired_test(
                    zh_nt, en_nt, lambda r: _to_float(r.get("thinking_tokens")),
                    allowed_task_ids=matched_quality_ids, seed=SEED + 2001, n_perm=n_perm, n_boot=n_boot,
                ),
                "thinking_utf8_bytes": task_level_paired_test(
                    zh_nt, en_nt, _get_thinking_bytes,
                    allowed_task_ids=matched_quality_ids, seed=SEED + 2002, n_perm=n_perm, n_boot=n_boot,
                ),
                "elapsed_s": task_level_paired_test(
                    zh_nt, en_nt, lambda r: _to_float(r.get("elapsed_s")),
                    allowed_task_ids=matched_quality_ids, seed=SEED + 2003, n_perm=n_perm, n_boot=n_boot,
                ),
            },
            "both_passed_strict_tests": {
                "thinking_tokens": task_level_paired_test(
                    zh_nt, en_nt, lambda r: _to_float(r.get("thinking_tokens")),
                    allowed_task_ids=both_passed_ids, seed=SEED + 2101, n_perm=n_perm, n_boot=n_boot,
                ),
                "thinking_utf8_bytes": task_level_paired_test(
                    zh_nt, en_nt, _get_thinking_bytes,
                    allowed_task_ids=both_passed_ids, seed=SEED + 2102, n_perm=n_perm, n_boot=n_boot,
                ),
                "elapsed_s": task_level_paired_test(
                    zh_nt, en_nt, lambda r: _to_float(r.get("elapsed_s")),
                    allowed_task_ids=both_passed_ids, seed=SEED + 2103, n_perm=n_perm, n_boot=n_boot,
                ),
            },
        }

        mq_tok = matched_compression["matched_quality_tests"]["thinking_tokens"]
        nt_tok = tests_nt["thinking_tokens"]
        co_primary_compression_pass = bool(
            (nt_tok.get("rel_pct") is not None and nt_tok["rel_pct"] <= -15.0 and (nt_tok.get("p_two_sided") or 1.0) < 0.05)
            and (mq_tok.get("rel_pct") is not None and mq_tok["rel_pct"] <= -10.0 and (mq_tok.get("p_two_sided") or 1.0) < 0.05)
        )
        co_primary_verdict = (
            "CO_PRIMARY_CONFIRMED"
            if (ni_score_primary_pass and ni_pass_primary_pass and co_primary_compression_pass)
            else (
                "QUALITY_NI_PASS_COMPRESSION_PARTIAL_OR_NULL"
                if (ni_score_primary_pass and ni_pass_primary_pass)
                else "QUALITY_NON_INFERIORITY_NOT_MET"
            )
        )

        co_primary = {
            "verdict": co_primary_verdict,
            "quality_non_inferiority": {
                "primary_margin_score": NI_SCORE_PRIMARY,
                "primary_margin_pass_rate": NI_PASS_PRIMARY,
                "strict_ref_score": NI_SCORE_STRICT,
                "strict_ref_pass_rate": NI_PASS_STRICT,
                "nt_score_diff": sc_nt.get("diff_mean"),
                "nt_score_ci95": sc_nt.get("boot_ci95_diff"),
                "nt_score_p": sc_nt.get("p_two_sided"),
                "nt_pass_diff": pr_nt.get("diff_mean"),
                "nt_pass_ci95": pr_nt.get("boot_ci95_diff"),
                "nt_pass_p": pr_nt.get("p_two_sided"),
                "passes_primary_score_ni": ni_score_primary_pass,
                "passes_primary_pass_ni": ni_pass_primary_pass,
                "passes_strict_score_ni": ni_score_strict_pass,
                "passes_strict_pass_ni": ni_pass_strict_pass,
            },
            "matched_quality_net_compression": matched_compression,
        }

        report3[mk] = {
            "zh_condition": zh_c,
            "en_condition": en_c,
            "full_itt": tests_itt,
            "non_truncated": tests_nt,
            "by_track_non_truncated": by_track_nt,
            "co_primary_endpoint": co_primary,
        }

        by_cond_coords = []
        by_track_cond_coords = []
        for cname in (en_c, zh_c):
            c_all = [r for r in m_recs if r["condition"] == cname]
            c_nt = [r for r in c_all if not r.get("is_truncated")]
            s_all = _summarize_group(c_all)
            s_nt = _summarize_group(c_nt)
            by_cond_coords.append({
                "model_key": mk,
                "condition": cname,
                "n": s_all.get("n", 0),
                "n_nt": s_nt.get("n", 0),
                "mean_thinking_tokens": (s_all.get("thinking_tokens") or {}).get("mean"),
                "mean_score": (s_all.get("score") or {}).get("mean"),
                "pass_rate": (s_all.get("pass_rate") or {}).get("mean"),
                "truncation_rate": s_all.get("trunc_rate"),
                "mean_thinking_tokens_nt": (s_nt.get("thinking_tokens") or {}).get("mean"),
                "mean_score_nt": (s_nt.get("score") or {}).get("mean"),
                "pass_rate_nt": (s_nt.get("pass_rate") or {}).get("mean"),
                "mean_entropy_bits_nt": (s_nt.get("mean_entropy_bits") or {}).get("mean"),
                "mean_elapsed_s_nt": (s_nt.get("elapsed_s") or {}).get("mean"),
            })
            for trk in tracks:
                ct_all = [r for r in c_all if r.get("track") == trk]
                ct_nt = [r for r in ct_all if not r.get("is_truncated")]
                st_all = _summarize_group(ct_all)
                st_nt = _summarize_group(ct_nt)
                by_track_cond_coords.append({
                    "model_key": mk,
                    "track": trk,
                    "condition": cname,
                    "n": st_all.get("n", 0),
                    "n_nt": st_nt.get("n", 0),
                    "mean_thinking_tokens": (st_all.get("thinking_tokens") or {}).get("mean"),
                    "mean_score": (st_all.get("score") or {}).get("mean"),
                    "pass_rate": (st_all.get("pass_rate") or {}).get("mean"),
                    "truncation_rate": st_all.get("trunc_rate"),
                    "mean_thinking_tokens_nt": (st_nt.get("thinking_tokens") or {}).get("mean"),
                    "mean_score_nt": (st_nt.get("score") or {}).get("mean"),
                    "pass_rate_nt": (st_nt.get("pass_rate") or {}).get("mean"),
                })

        pareto_report[mk] = {
            "zh_condition": zh_c,
            "en_condition": en_c,
            "quadrants_non_truncated": dict(quad_nt_by_track),
            "quadrants_itt": dict(quad_itt_by_track),
            "pareto_coordinates": {
                "by_condition_overall": by_cond_coords,
                "by_track_condition": by_track_cond_coords,
                "by_task": per_task_coords,
            },
        }

        ent_nt = tests_nt["mean_entropy_bits"]
        ent_itt = tests_itt["mean_entropy_bits"]
        d0_nt = tests_nt["d0_entropy_bits"]
        h1_verdict = "NOT_APPLICABLE_NO_LOGPROBS"
        if ent_nt.get("k_tasks", 0) > 0 and ent_nt.get("diff_mean") is not None:
            dh = ent_nt["diff_mean"]
            ph = ent_nt["p_two_sided"]
            itt_dh = ent_itt.get("diff_mean")
            if dh <= -0.10 and ph < 0.05 and (itt_dh is not None and itt_dh < 0):
                h1_verdict = "SUPPORTED"
            elif dh > 0 or abs(dh) < 0.05 or ph >= 0.05:
                h1_verdict = "FALSIFIED"
            else:
                h1_verdict = "WEAK_SUPPORT_BELOW_TARGET"

        h2_verdict = "INSUFFICIENT_DATA"
        if nt_tok.get("k_tasks", 0) > 0 and nt_tok.get("rel_pct") is not None:
            rp = nt_tok["rel_pct"]
            pt = nt_tok["p_two_sided"]
            ci_hi = (nt_tok.get("boot_ci95_diff") or [None, None])[1]
            mq_rp = mq_tok.get("rel_pct")
            mq_p = mq_tok.get("p_two_sided")
            mq_pass = bool(mq_rp is not None and mq_rp <= -10.0 and mq_p is not None and mq_p < 0.05)
            if rp <= -15.0 and pt < 0.05 and (ci_hi is not None and ci_hi < 0) and mq_pass:
                h2_verdict = "SUPPORTED"
            elif (rp > 5.0 and pt < 0.05) or rp > -5.0 or pt >= 0.05:
                h2_verdict = "FALSIFIED"
            else:
                h2_verdict = "PARTIAL_COMPRESSION"

        sc_ci_hi = (sc_nt.get("boot_ci95_diff") or [None, None])[1]
        itt_sc = tests_itt["score"]
        itt_pr = tests_itt["passed"]
        itt_sc_ci_hi = (itt_sc.get("boot_ci95_diff") or [None, None])[1]
        nt_score_inf = bool(sc_ci_hi is not None and sc_ci_hi < NI_SCORE_PRIMARY and (sc_nt.get("p_two_sided") or 1.0) < 0.05)
        itt_score_inf = bool(itt_sc_ci_hi is not None and itt_sc_ci_hi < NI_SCORE_PRIMARY and (itt_sc.get("p_two_sided") or 1.0) < 0.05)
        nt_pass_inf = bool(pr_nt.get("diff_mean") is not None and pr_nt["diff_mean"] <= -0.05 and (pr_nt.get("p_two_sided") or 1.0) < 0.05)
        itt_pass_inf = bool(itt_pr.get("diff_mean") is not None and itt_pr["diff_mean"] <= -0.05 and (itt_pr.get("p_two_sided") or 1.0) < 0.05)
        if nt_score_inf or itt_score_inf or nt_pass_inf or itt_pass_inf:
            h3_verdict = "FALSIFIED_SIGNIFICANT_INFERIORITY"
        elif ni_score_strict_pass and ni_pass_strict_pass:
            h3_verdict = "NON_INFERIOR_STRICT_AND_PRIMARY"
        elif ni_score_primary_pass and ni_pass_primary_pass:
            h3_verdict = "NON_INFERIOR_PRIMARY"
        else:
            h3_verdict = "INCONCLUSIVE_CI_CROSSES_MARGIN"

        # H4 (v5): Frontier EN Baseline Discrimination Window [30%, 65%] + Descriptive v2.2 Code Telemetry
        en_pass_overall = summarize_nums([
            1.0 if r.get("passed") is True else (0.0 if r.get("passed") is False else None) for r in en_all
        ])["mean"]
        en_pass_by_track: dict[str, float | None] = {}
        for trk in tracks:
            et = [r for r in en_all if r.get("track") == trk]
            en_pass_by_track[trk] = summarize_nums([
                1.0 if r.get("passed") is True else (0.0 if r.get("passed") is False else None) for r in et
            ])["mean"]
        if en_pass_overall is None:
            h4_verdict = "INSUFFICIENT_DATA"
        elif FRONTIER_EN_PASS_LOW <= en_pass_overall <= FRONTIER_EN_PASS_HIGH:
            h4_verdict = "IN_FRONTIER_WINDOW_30_65"
        elif en_pass_overall > FRONTIER_EN_PASS_HIGH:
            h4_verdict = "CEILING_RISK_GT_65"
        else:
            h4_verdict = "FLOOR_RISK_LT_30"

        code_zh = [r for r in zh_all if r.get("track") == "code"]
        code_en = [r for r in en_all if r.get("track") == "code"]
        cs_zh = summarize_nums([_to_float(r.get("cot_code_share")) for r in code_zh])["mean"]
        cs_en = summarize_nums([_to_float(r.get("cot_code_share")) for r in code_en])["mean"]
        dr_zh = summarize_nums([_to_float(r.get("cot_draft_rewrites")) for r in code_zh])["median"]
        dr_en = summarize_nums([_to_float(r.get("cot_draft_rewrites")) for r in code_en])["median"]

        hypotheses[mk] = {
            "co_primary_pareto_verdict": co_primary_verdict,
            "H1_whitebox_entropy_drop": {
                "verdict": h1_verdict,
                "diff_bits_nt": ent_nt.get("diff_mean"),
                "diff_bits_itt": ent_itt.get("diff_mean"),
                "p": ent_nt.get("p_two_sided"),
                "d0_diff_bits_nt": d0_nt.get("diff_mean"),
                "d0_p_nt": d0_nt.get("p_two_sided"),
            },
            "H2_nontrunc_thinking_compression": {
                "verdict": h2_verdict,
                "all_nt_rel_pct": nt_tok.get("rel_pct"),
                "all_nt_p": nt_tok.get("p_two_sided"),
                "matched_quality_rel_pct": mq_tok.get("rel_pct"),
                "matched_quality_p": mq_tok.get("p_two_sided"),
            },
            "H3_quality_non_inferiority": {
                "verdict": h3_verdict,
                "nt_score_diff": sc_nt.get("diff_mean"),
                "nt_score_ci95": sc_nt.get("boot_ci95_diff"),
                "nt_pass_diff": pr_nt.get("diff_mean"),
                "nt_pass_ci95": pr_nt.get("boot_ci95_diff"),
                "itt_score_diff": itt_sc.get("diff_mean"),
                "itt_score_ci95": itt_sc.get("boot_ci95_diff"),
                "itt_pass_diff": itt_pr.get("diff_mean"),
                "itt_pass_p": itt_pr.get("p_two_sided"),
            },
            "H4_frontier_discrimination_and_code_telemetry": {
                "verdict": h4_verdict,
                "en_baseline_pass_rate": en_pass_overall,
                "en_baseline_pass_by_track": en_pass_by_track,
                "protocol_v22_note": "v2.2 removed v2.1 no-full-source-draft ban; code share/rewrites reported descriptively.",
                "code_track_zh_share_mean": cs_zh,
                "code_track_en_share_mean": cs_en,
                "code_track_zh_rewrites_median": dr_zh,
                "code_track_en_rewrites_median": dr_en,
            },
        }

    return report3, pareto_report, hypotheses


def build_report_4_bifurcation_sensitivity(
    records: list[dict[str, Any]],
    pairs: dict[str, tuple[str, str]],
    n_perm: int = DEFAULT_N_PERM,
    n_boot: int = DEFAULT_N_BOOT,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for mk, (zh_c, en_c) in pairs.items():
        m_recs = [r for r in records if r["model_key"] == mk]
        zh_all = [r for r in m_recs if r["condition"] == zh_c]
        en_all = [r for r in m_recs if r["condition"] == en_c]

        zh_pp = [r for r in zh_all if r.get("dominant_cot_lang") == "zh"]
        en_pp = [r for r in en_all if r.get("dominant_cot_lang") == "en"]
        dom_zh = [r for r in m_recs if r.get("dominant_cot_lang") == "zh"]
        dom_en = [r for r in m_recs if r.get("dominant_cot_lang") == "en"]

        within_arm: dict[str, Any] = {}
        total_drifted = 0
        for cname, pool, expected_lang in ((zh_c, zh_all, "zh"), (en_c, en_all, "en")):
            by_dom: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in pool:
                by_dom[str(r.get("dominant_cot_lang") or "none")].append(r)
            compliant = by_dom.get(expected_lang, [])
            non_compliant = [r for r in pool if str(r.get("dominant_cot_lang") or "none") != expected_lang]
            total_drifted += len(non_compliant)
            bifurcated = len(non_compliant) > 0
            nc_tasks = {r["task_id"] for r in non_compliant}
            comp_on_nc_tasks = [r for r in compliant if r["task_id"] in nc_tasks]
            within_arm[cname] = {
                "expected_lang": expected_lang,
                "n_total": len(pool),
                "n_compliant": len(compliant),
                "n_non_compliant_bifurcated": len(non_compliant),
                "bifurcation_rate": round(len(non_compliant) / max(1, len(pool)), 4),
                "subgroups_by_dominant_lang": {lang: _summarize_group(items) for lang, items in sorted(by_dom.items())},
                "drifted_task_ids": sorted(nc_tasks),
                "compliant_on_drifted_tasks_summary": _summarize_group(comp_on_nc_tasks) if bifurcated else None,
                "non_compliant_summary": _summarize_group(non_compliant) if bifurcated else None,
            }

        def _nt(xs: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [r for r in xs if not r.get("is_truncated")]

        sens_metrics = (
            ("score", lambda r: _to_float(r.get("score"))),
            ("thinking_tokens", lambda r: _to_float(r.get("thinking_tokens"))),
            ("mean_entropy_bits", lambda r: _to_float(r.get("mean_entropy_bits"))),
        )
        sensitivity_table: dict[str, Any] = {}
        for mkey, mfn in sens_metrics:
            sensitivity_table[mkey] = {
                "itt_nt": task_level_paired_test(_nt(zh_all), _nt(en_all), mfn, seed=SEED + 3001, n_perm=n_perm, n_boot=n_boot),
                "per_protocol_nt": task_level_paired_test(_nt(zh_pp), _nt(en_pp), mfn, seed=SEED + 3002, n_perm=n_perm, n_boot=n_boot),
                "as_treated_nt": task_level_paired_test(_nt(dom_zh), _nt(dom_en), mfn, seed=SEED + 3003, n_perm=n_perm, n_boot=n_boot),
            }

        status = (
            "CLEAN_MANIPULATION_ZERO_BIFURCATION"
            if total_drifted == 0
            else f"BIFURCATION_DETECTED(n_drifted={total_drifted})"
        )
        out[mk] = {
            "status": status,
            "total_non_compliant_runs": total_drifted,
            "within_arm_bifurcation": within_arm,
            "effect_sensitivity_itt_vs_pp_vs_at": sensitivity_table,
        }
    return out


# ---------------------------------------------------------------------------
# Report 6: Pre-Registered Density Subgroup (`cjk_dense` vs `symbol_dense`)
#           & As-Treated ZH Compliance Bifurcation
# ---------------------------------------------------------------------------


def load_task_density_map(tasks_file: str | Path | None = None) -> dict[str, str]:
    """Load `task_id -> density_group` mapping from a task manifest JSON."""
    if tasks_file is not None and str(tasks_file).strip():
        p = Path(tasks_file)
        if not p.exists():
            raise FileNotFoundError(f"Task manifest not found: {p}")
    else:
        p = DEFAULT_FORMAL_TASKS_PATH
        if not p.exists():
            return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    items = raw if isinstance(raw, list) else (raw.get("tasks") if isinstance(raw, dict) else [])
    mapping: dict[str, str] = {}
    for entry in items or []:
        if not isinstance(entry, dict):
            continue
        tid = entry.get("id")
        dg = entry.get("density_group")
        if isinstance(tid, str) and isinstance(dg, str) and dg.strip():
            mapping[tid] = dg.strip()
    return mapping


def _classify_zh_compliance_bucket(rec: dict[str, Any]) -> str:
    """Partition ZH-assigned runs into `pure_zh`, `token0_en`, or `early_drifted_en`."""
    init_lang = str(rec.get("initial_cot_lang") or "").lower()
    dom_lang = str(rec.get("dominant_cot_lang") or "none").lower()
    edp = rec.get("early_drift_pos")
    edp_f = float(edp) if isinstance(edp, (int, float)) and not isinstance(edp, bool) else None

    if init_lang == "en" or (edp_f is not None and edp_f <= 0.0):
        return "token0_en"
    if dom_lang != "zh" or (edp_f is not None and edp_f < 0.50):
        return "early_drifted_en"
    return "pure_zh"


def _compute_pareto_for_cohort(
    zh_recs: list[dict[str, Any]],
    en_recs: list[dict[str, Any]],
    task_ids: list[str],
) -> dict[str, Any]:
    quad_keys = (
        "Q1_PARETO_DOMINANT",
        "Q2_SHORTER_BUT_QUALITY_LOSS",
        "Q3_SAME_OR_BETTER_BUT_LONGER",
        "Q4_LONGER_AND_QUALITY_LOSS",
        "UNPAIRED",
    )
    by_q: dict[str, list[str]] = {q: [] for q in quad_keys}
    for tid in sorted(task_ids):
        zt = [r for r in zh_recs if r["task_id"] == tid]
        et = [r for r in en_recs if r["task_id"] == tid]
        z_sc = summarize_nums([_to_float(x.get("score")) for x in zt])["mean"]
        e_sc = summarize_nums([_to_float(x.get("score")) for x in et])["mean"]
        z_tok = summarize_nums([_to_float(x.get("thinking_tokens")) for x in zt])["mean"]
        e_tok = summarize_nums([_to_float(x.get("thinking_tokens")) for x in et])["mean"]
        d_sc = (z_sc - e_sc) if (z_sc is not None and e_sc is not None) else None
        d_tok = (z_tok - e_tok) if (z_tok is not None and e_tok is not None) else None
        q = _classify_pareto_quadrant(d_sc, d_tok)
        by_q[q].append(tid)
    return {
        "counts": {q: len(by_q[q]) for q in quad_keys},
        "task_ids": by_q,
    }


def build_report_6_density_subgroup_and_compliance(
    records: list[dict[str, Any]],
    pairs: dict[str, tuple[str, str]],
    task_density_map: dict[str, str] | None = None,
    n_perm: int = DEFAULT_N_PERM,
    n_boot: int = DEFAULT_N_BOOT,
) -> dict[str, Any]:
    """
    Pre-Registered Density Subgroup (`cjk_dense` vs `symbol_dense`) &
    As-Treated ZH Compliance Bifurcation (ITT vs Pure-ZH vs Token-0/Early-Drifted-EN)
    with Task-Level exact permutation p-values & Pareto Q1..Q4 counts per subgroup and model.
    """
    dmap = dict(task_density_map or {})
    for r in records:
        tid = str(r["task_id"])
        if tid not in dmap and isinstance(r.get("density_group"), str) and r["density_group"].strip():
            dmap[tid] = r["density_group"].strip()

    present_groups = [dg for dg in DENSITY_GROUP_ORDER if any(dmap.get(str(r["task_id"])) == dg for r in records)]
    extra_groups = sorted({
        dmap[str(r["task_id"])]
        for r in records
        if str(r["task_id"]) in dmap and dmap[str(r["task_id"])] not in DENSITY_GROUP_ORDER
    })
    has_unassigned = any(str(r["task_id"]) not in dmap for r in records)
    subgroup_keys = present_groups + extra_groups + (["unassigned"] if has_unassigned else []) + ["ALL"]

    r6_metrics = (
        ("score", lambda r: _to_float(r.get("score"))),
        ("passed", lambda r: (1.0 if r.get("passed") is True else (0.0 if r.get("passed") is False else None))),
        ("thinking_tokens", lambda r: _to_float(r.get("thinking_tokens"))),
        ("thinking_utf8_bytes", _get_thinking_bytes),
        ("mean_entropy_bits", lambda r: _to_float(r.get("mean_entropy_bits"))),
        ("elapsed_s", lambda r: _to_float(r.get("elapsed_s"))),
    )

    def _run_suite(zh_pool: list[dict[str, Any]], en_pool: list[dict[str, Any]], seed_offset: int) -> dict[str, Any]:
        return {
            mkey: task_level_paired_test(
                zh_pool, en_pool, mfn, seed=SEED + seed_offset + idx * 13, n_perm=n_perm, n_boot=n_boot
            )
            for idx, (mkey, mfn) in enumerate(r6_metrics)
        }

    out_models: dict[str, Any] = {}
    for mk, (zh_c, en_c) in pairs.items():
        m_recs = [r for r in records if r["model_key"] == mk]
        subgroups_out: dict[str, Any] = {}

        for sg_idx, sg in enumerate(subgroup_keys):
            if sg == "ALL":
                sub = m_recs
            elif sg == "unassigned":
                sub = [r for r in m_recs if str(r["task_id"]) not in dmap]
            else:
                sub = [r for r in m_recs if dmap.get(str(r["task_id"])) == sg]

            zh_sub = [r for r in sub if r["condition"] == zh_c]
            en_sub = [r for r in sub if r["condition"] == en_c]
            zh_nt = [r for r in zh_sub if not r.get("is_truncated")]
            en_nt = [r for r in en_sub if not r.get("is_truncated")]

            zh_pure = [r for r in zh_sub if _classify_zh_compliance_bucket(r) == "pure_zh"]
            zh_tok0 = [r for r in zh_sub if _classify_zh_compliance_bucket(r) == "token0_en"]
            zh_early = [r for r in zh_sub if _classify_zh_compliance_bucket(r) == "early_drifted_en"]
            zh_drifted = zh_tok0 + zh_early

            zh_pure_nt = [r for r in zh_pure if not r.get("is_truncated")]
            zh_drifted_nt = [r for r in zh_drifted if not r.get("is_truncated")]

            tids = sorted({str(r["task_id"]) for r in sub})
            n_zh = len(zh_sub)
            base_seed = 6000 + sg_idx * 200

            subgroups_out[sg] = {
                "density_group": sg,
                "k_tasks": len(tids),
                "task_ids": tids,
                "n_zh": n_zh,
                "n_en": len(en_sub),
                "compliance_breakdown": {
                    "pure_zh_count": len(zh_pure),
                    "pure_zh_rate": round(len(zh_pure) / n_zh, 4) if n_zh > 0 else None,
                    "token0_en_count": len(zh_tok0),
                    "token0_en_rate": round(len(zh_tok0) / n_zh, 4) if n_zh > 0 else None,
                    "early_drifted_en_count": len(zh_early),
                    "early_drifted_en_rate": round(len(zh_early) / n_zh, 4) if n_zh > 0 else None,
                    "drifted_total_count": len(zh_drifted),
                    "drifted_total_rate": round(len(zh_drifted) / n_zh, 4) if n_zh > 0 else None,
                },
                "summaries": {
                    "en_baseline": _summarize_group(en_sub),
                    "itt_zh": _summarize_group(zh_sub),
                    "as_treated_pure_zh": _summarize_group(zh_pure),
                    "as_treated_drifted_en": _summarize_group(zh_drifted),
                    "token0_en_only": _summarize_group(zh_tok0),
                    "early_drifted_en_only": _summarize_group(zh_early),
                },
                "task_level_tests": {
                    "itt_all": _run_suite(zh_sub, en_sub, base_seed + 0),
                    "itt_nt": _run_suite(zh_nt, en_nt, base_seed + 30),
                    "as_treated_pure_zh_all": _run_suite(zh_pure, en_sub, base_seed + 60),
                    "as_treated_pure_zh_nt": _run_suite(zh_pure_nt, en_nt, base_seed + 90),
                    "as_treated_drifted_en_all": _run_suite(zh_drifted, en_sub, base_seed + 120),
                    "as_treated_drifted_en_nt": _run_suite(zh_drifted_nt, en_nt, base_seed + 150),
                },
                "pareto_quadrants": {
                    "itt_all": _compute_pareto_for_cohort(zh_sub, en_sub, tids),
                    "itt_nt": _compute_pareto_for_cohort(zh_nt, en_nt, tids),
                    "as_treated_pure_zh_nt": _compute_pareto_for_cohort(zh_pure_nt, en_nt, tids),
                    "as_treated_drifted_en_nt": _compute_pareto_for_cohort(zh_drifted_nt, en_nt, tids),
                },
            }

        interaction = None
        if "cjk_dense" in subgroups_out and "symbol_dense" in subgroups_out:
            cjk_b = subgroups_out["cjk_dense"]
            sym_b = subgroups_out["symbol_dense"]
            cjk_pr = cjk_b["compliance_breakdown"]["pure_zh_rate"]
            sym_pr = sym_b["compliance_breakdown"]["pure_zh_rate"]
            cjk_dr = cjk_b["compliance_breakdown"]["drifted_total_rate"]
            sym_dr = sym_b["compliance_breakdown"]["drifted_total_rate"]
            interaction = {
                "cjk_dense_k": cjk_b["k_tasks"],
                "symbol_dense_k": sym_b["k_tasks"],
                "pure_zh_compliance_gap_pp": (
                    round((cjk_pr - sym_pr) * 100.0, 2) if (cjk_pr is not None and sym_pr is not None) else None
                ),
                "drifted_rate_gap_pp": (
                    round((sym_dr - cjk_dr) * 100.0, 2) if (cjk_dr is not None and sym_dr is not None) else None
                ),
                "itt_nt_tok_rel_pct": {
                    "cjk_dense": cjk_b["task_level_tests"]["itt_nt"]["thinking_tokens"].get("rel_pct"),
                    "symbol_dense": sym_b["task_level_tests"]["itt_nt"]["thinking_tokens"].get("rel_pct"),
                },
                "pure_zh_nt_tok_rel_pct": {
                    "cjk_dense": cjk_b["task_level_tests"]["as_treated_pure_zh_nt"]["thinking_tokens"].get("rel_pct"),
                    "symbol_dense": sym_b["task_level_tests"]["as_treated_pure_zh_nt"]["thinking_tokens"].get("rel_pct"),
                },
                "drifted_en_nt_conflict_tax": {
                    "cjk_dense_tok_rel_pct": cjk_b["task_level_tests"]["as_treated_drifted_en_nt"]["thinking_tokens"].get("rel_pct"),
                    "symbol_dense_tok_rel_pct": sym_b["task_level_tests"]["as_treated_drifted_en_nt"]["thinking_tokens"].get("rel_pct"),
                    "symbol_dense_score_diff": sym_b["task_level_tests"]["as_treated_drifted_en_nt"]["score"].get("diff_mean"),
                },
                "pareto_q1_counts_nt": {
                    "cjk_dense": cjk_b["pareto_quadrants"]["itt_nt"]["counts"]["Q1_PARETO_DOMINANT"],
                    "symbol_dense": sym_b["pareto_quadrants"]["itt_nt"]["counts"]["Q1_PARETO_DOMINANT"],
                },
            }

        out_models[mk] = {
            "zh_condition": zh_c,
            "en_condition": en_c,
            "subgroups": subgroups_out,
            "density_interaction": interaction,
        }

    return {
        "density_groups_present": [k for k in subgroup_keys if k != "ALL"],
        "mapped_task_count": len(dmap),
        "by_model": out_models,
    }


# ---------------------------------------------------------------------------
# Full Analysis Entrypoint & Markdown Renderer
# ---------------------------------------------------------------------------


def analyze_v5(
    jsonl_paths: list[str | Path],
    zh_cond: str = "",
    en_cond: str = "",
    n_perm: int = DEFAULT_N_PERM,
    n_boot: int = DEFAULT_N_BOOT,
    tasks_file: str | Path | None = None,
) -> dict[str, Any]:
    records = load_v5_records(jsonl_paths)
    pairs = detect_condition_pairs(records, zh_override=zh_cond, en_override=en_cond)
    task_density_map = load_task_density_map(tasks_file)

    r1 = build_report_1_itt_vs_as_treated(records)
    r2 = build_report_2_dual_scope(records, pairs)
    r3, r5_pareto, hyps = build_report_3_and_5_task_level_and_pareto(records, pairs, n_perm=n_perm, n_boot=n_boot)
    r4 = build_report_4_bifurcation_sensitivity(records, pairs, n_perm=n_perm, n_boot=n_boot)
    r6 = build_report_6_density_subgroup_and_compliance(
        records, pairs, task_density_map=task_density_map, n_perm=n_perm, n_boot=n_boot
    )

    return {
        "schema_version": 5,
        "protocol_version": "v2.2",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "sources": [str(p) for p in jsonl_paths],
        "tasks_file": str(tasks_file) if tasks_file else None,
        "n_records_dedup": len(records),
        "n_unique_tasks": len({r["task_id"] for r in records}),
        "seed": SEED,
        "n_perm": n_perm,
        "n_boot": n_boot,
        "condition_pairs": {mk: {"zh": z, "en": e} for mk, (z, e) in pairs.items()},
        "report_1_itt_vs_as_treated": r1,
        "report_2_itt_vs_nontruncated": r2,
        "report_3_task_level_clustered": r3,
        "report_4_bifurcation_sensitivity": r4,
        "report_5_pareto_quadrants": r5_pareto,
        "report_6_density_subgroup_and_compliance": r6,
        "hypotheses_verdict": hyps,
    }


def _fmt(val: Any, digits: int = 2, suffix: str = "") -> str:
    if val is None:
        return "—"
    if isinstance(val, (int, float)):
        return f"{val:.{digits}f}{suffix}"
    return str(val)


def _fmt_pct_rate(val: Any) -> str:
    if val is None:
        return "—"
    return f"{float(val) * 100.0:.1f}%"


def render_markdown_v5(rep: dict[str, Any]) -> str:
    lines: list[str] = [
        "# CoT-Lang-Bench v5 — Task-Level 统计与「质量 × 思考量」帕累托分析报告",
        "",
        f"- 协议版本：`{rep.get('protocol_version', 'v2.2')}`（赛道：`math` / `code` / `audit`）",
        f"- 生成时间：`{rep['timestamp']}`",
        f"- 有效去重轨迹数：`{rep['n_records_dedup']}`（独立题目 `K = {rep['n_unique_tasks']}`）",
        f"- 统计引擎：Task-Level 配对符号翻转置换（`K <= 14` 精确 $2^K$ 穷举，否则 `{rep['n_perm']}` 次，seed `{rep['seed']}`）+ Task-Level Cluster Bootstrap 95% CI（`{rep['n_boot']}` 次）",
        "",
        "---",
        "",
        "## 一、联合主终点与假设（H1～H4）总判",
        "",
    ]

    for mk, hv in rep["hypotheses_verdict"].items():
        cp = rep["report_3_task_level_clustered"][mk]["co_primary_endpoint"]
        ni = cp["quality_non_inferiority"]
        mq = cp["matched_quality_net_compression"]
        mq_tok = mq["matched_quality_tests"]["thinking_tokens"]
        mq_byt = mq["matched_quality_tests"]["thinking_utf8_bytes"]
        mq_el = mq["matched_quality_tests"]["elapsed_s"]
        h4 = hv["H4_frontier_discrimination_and_code_telemetry"]
        lines.extend([
            f"### 模型：`{mk}` — 联合主终点判定：**`{hv['co_primary_pareto_verdict']}`**",
            "",
            "| 检验项 | 观测差值 (ZH - EN) | 95% Cluster CI | Task-Level p | 判定 |",
            "| :--- | :-: | :-: | :-: | :--- |",
            f"| **联合主终点 A1：非截断得分非劣效**（主界 `-0.30` / 严苛 `-0.10`） | `{_fmt(ni['nt_score_diff'], 3)}` | `{ni['nt_score_ci95']}` | `{_fmt(ni['nt_score_p'], 4)}` | 主界 `{'PASS' if ni['passes_primary_score_ni'] else 'FAIL'}` / 严苛 `{'PASS' if ni['passes_strict_score_ni'] else 'FAIL'}` |",
            f"| **联合主终点 A2：非截断 Pass@1 非劣效**（主界 `-3.0pp` / 严苛 `-1.0pp`） | `{_fmt(ni['nt_pass_diff']*100 if ni['nt_pass_diff'] is not None else None, 2, 'pp')}` | `{[round(x*100, 2) for x in ni['nt_pass_ci95']] if ni['nt_pass_ci95'] else None}` | `{_fmt(ni['nt_pass_p'], 4)}` | 主界 `{'PASS' if ni['passes_primary_pass_ni'] else 'FAIL'}` / 严苛 `{'PASS' if ni['passes_strict_pass_ni'] else 'FAIL'}` |",
            f"| **联合主终点 B：同质题对净省思考 Token**（`K={mq['matched_quality_task_count']}` 题） | `{_fmt(mq_tok.get('rel_pct'), 2, '%')}` (`{_fmt(mq_tok.get('diff_mean'), 1)}`) | `{mq_tok.get('boot_ci95_rel_pct')}%` | `{_fmt(mq_tok.get('p_two_sided'), 5)}` | UTF-8 `{_fmt(mq_byt.get('rel_pct'), 2, '%')}` / 耗时 `{_fmt(mq_el.get('rel_pct'), 2, '%')}` |",
            f"| **H1 纯语言白盒降熵**（非截断 Top-5 香农熵） | `{_fmt(hv['H1_whitebox_entropy_drop']['diff_bits_nt'], 4, ' bits')}` | — | `{_fmt(hv['H1_whitebox_entropy_drop']['p'], 5)}` | `{hv['H1_whitebox_entropy_drop']['verdict']}` |",
            f"| **H2 全量非截断思考量压缩** | `{_fmt(hv['H2_nontrunc_thinking_compression']['all_nt_rel_pct'], 2, '%')}` | — | `{_fmt(hv['H2_nontrunc_thinking_compression']['all_nt_p'], 5)}` | `{hv['H2_nontrunc_thinking_compression']['verdict']}` |",
            f"| **H3 非截断准确率非劣效总判** | `{_fmt(ni['nt_score_diff'], 3)}` | `{ni['nt_score_ci95']}` | `{_fmt(ni['nt_score_p'], 4)}` | `{hv['H3_quality_non_inferiority']['verdict']}` |",
            f"| **H4 前沿区分度窗口（EN 30%～65%）& v2.2 代码观测** | EN Pass@1 `{_fmt_pct_rate(h4['en_baseline_pass_rate'])}` | code 占比 ZH `{_fmt_pct_rate(h4['code_track_zh_share_mean'])}` / EN `{_fmt_pct_rate(h4['code_track_en_share_mean'])}` | — | `{h4['verdict']}` |",
            "",
        ])

    lines.extend([
        "---",
        "",
        "## 二、报表 1：ITT（按实验分组）vs As-Treated（按实得 `dominant_cot_lang`）并列总表",
        "",
        "### 1A. ITT（Intent-to-Treat，按实验分配条件）",
        "",
        "| 模型 | 条件 | n | 截断率 | 早漂率 (<0.5) | 实得语言 (zh/en/mix) | 合规率 | 均分 | Pass@1 | 思考 Tok | UTF-8 字节 | Top-5 熵 | 代码占比 | 耗时 (s) |",
        "| :--- | :--- | -: | -: | -: | :-: | -: | -: | -: | -: | -: | -: | -: | -: |",
    ])
    for _, row in rep["report_1_itt_vs_as_treated"]["itt"].items():
        d = row["dominant_lang_dist"]
        dist_s = f"{d['zh']}/{d['en']}/{d['mixed']}"
        lines.append(
            f"| `{row['model_key']}` | `{row['condition']}` | {row['n']} | {_fmt_pct_rate(row['trunc_rate'])} | "
            f"{_fmt_pct_rate(row['early_drift_rate'])} | `{dist_s}` | {_fmt_pct_rate(row['lang_compliance_rate'])} | "
            f"{_fmt(row['score']['mean'], 2)} | {_fmt_pct_rate(row['pass_rate']['mean'])} | "
            f"{_fmt(row['thinking_tokens']['mean'], 1)} | {_fmt(row['thinking_utf8_bytes']['mean'], 0)} | "
            f"{_fmt(row['mean_entropy_bits']['mean'], 4)} | {_fmt_pct_rate(row['cot_code_share']['mean'])} | "
            f"{_fmt(row['elapsed_s']['mean'], 1)} |"
        )

    lines.extend([
        "",
        "### 1B. As-Treated（严格按实得 `dominant_cot_lang` 重分组，防止漂英污染中文组）",
        "",
        "| 模型 | 实得思考语言 | n | 截断率 | 均分 | Pass@1 | 思考 Tok | UTF-8 字节 | Top-5 熵 | 代码占比 | 耗时 (s) |",
        "| :--- | :-: | -: | -: | -: | -: | -: | -: | -: | -: | -: |",
    ])
    for _, row in rep["report_1_itt_vs_as_treated"]["as_treated"].items():
        lines.append(
            f"| `{row['model_key']}` | **`{row['dominant_cot_lang']}`** | {row['n']} | {_fmt_pct_rate(row['trunc_rate'])} | "
            f"{_fmt(row['score']['mean'], 2)} | {_fmt_pct_rate(row['pass_rate']['mean'])} | "
            f"{_fmt(row['thinking_tokens']['mean'], 1)} | {_fmt(row['thinking_utf8_bytes']['mean'], 0)} | "
            f"{_fmt(row['mean_entropy_bits']['mean'], 4)} | {_fmt_pct_rate(row['cot_code_share']['mean'])} | "
            f"{_fmt(row['elapsed_s']['mean'], 1)} |"
        )

    lines.extend([
        "",
        "---",
        "",
        "## 三、报表 2：全量 ITT vs 严格非截断子集（Non-Truncated Only）双口径分赛道对照",
        "",
    ])
    for mk, blk in rep["report_2_itt_vs_nontruncated"].items():
        lines.extend([
            f"### `{mk}`（`{blk['zh_condition']}` vs `{blk['en_condition']}`）",
            "",
            "| 赛道 | 口径 | n (ZH/EN) | 截断率 (ZH/EN) | 均分 (ZH / EN / Δ) | 思考 Tok (ZH / EN / Δ%) | UTF-8 Δ% | Top-5 熵 Δ | 截断不对称警示 |",
            "| :--- | :--- | :-: | :-: | :-: | :-: | -: | -: | :-: |",
        ])
        for trk, tr_data in blk["by_track"].items():
            for scope_key, scope_lbl in (("itt", "全量 ITT"), ("non_truncated", "非截断 Only")):
                sc_d = tr_data[scope_key]
                zh_s, en_s = sc_d["zh"], sc_d["en"]
                warn = f"⚠️ 差{tr_data['truncation_rate_gap_pp']:.1f}pp" if (scope_key == "itt" and tr_data["truncation_asymmetry_flag"]) else "OK"
                lines.append(
                    f"| `{trk}` | {scope_lbl} | {zh_s.get('n',0)}/{en_s.get('n',0)} | "
                    f"{_fmt_pct_rate(zh_s.get('trunc_rate'))}/{_fmt_pct_rate(en_s.get('trunc_rate'))} | "
                    f"{_fmt((zh_s.get('score') or {}).get('mean'),2)} / {_fmt((en_s.get('score') or {}).get('mean'),2)} / `{_fmt(sc_d['delta_score'],2)}` | "
                    f"{_fmt((zh_s.get('thinking_tokens') or {}).get('mean'),0)} / {_fmt((en_s.get('thinking_tokens') or {}).get('mean'),0)} / `{_fmt(sc_d['delta_think_tok_pct'],1,'%')}` | "
                    f"`{_fmt(sc_d['delta_utf8_pct'],1,'%')}` | `{_fmt(sc_d['delta_entropy_bits'],4)}` | {warn} |"
                )
        lines.append("")

    lines.extend([
        "---",
        "",
        "## 四、报表 3：Task-Level 聚类精确配对置换检验 + Cluster Bootstrap 95% CI",
        "",
    ])
    for mk, blk in rep["report_3_task_level_clustered"].items():
        lines.extend([
            f"### `{mk}`（非截断主口径 + 全量 ITT 对照，`{blk['zh_condition']} - {blk['en_condition']}`）",
            "",
            "| 指标 | 口径 | 独立题数 K | ZH 均值 | EN 均值 | 差值 Δ (Δ%) | Cluster 95% CI | 置换方式 | 双尾 p |",
            "| :--- | :--- | -: | -: | -: | :-: | :-: | :-: | -: |",
        ])
        for m_key, m_label, _ in PRIMARY_METRICS[:8]:
            for sc_key, sc_lbl in (("non_truncated", "非截断"), ("full_itt", "全量 ITT")):
                t = blk[sc_key].get(m_key) or {}
                if t.get("k_tasks", 0) == 0:
                    continue
                lines.append(
                    f"| {m_label} | {sc_lbl} | {t['k_tasks']} | {_fmt(t['mean_a'], 3)} | {_fmt(t['mean_b'], 3)} | "
                    f"`{_fmt(t['diff_mean'], 3)}` ({_fmt(t['rel_pct'], 1, '%')}) | `{t['boot_ci95_diff']}` | "
                    f"{t['perm_method']} | **`{_fmt(t['p_two_sided'], 5)}`** |"
                )
        lines.append("")

    lines.extend([
        "---",
        "",
        "## 五、报表 5：「质量 × 思考量」帕累托四象限逐题/分赛道诊断（非截断主口径）",
        "",
    ])
    q_labels = [
        ("Q1_PARETO_DOMINANT", "Q1 帕累托占优（不掉分且更短）"),
        ("Q2_SHORTER_BUT_QUALITY_LOSS", "Q2 省量掉质权衡（更短但掉分 >0.1）"),
        ("Q3_SAME_OR_BETTER_BUT_LONGER", "Q3 不掉分但更长"),
        ("Q4_LONGER_AND_QUALITY_LOSS", "Q4 更长且掉分"),
        ("UNPAIRED", "未配对（单侧全截断）"),
    ]
    for mk, pblk in rep["report_5_pareto_quadrants"].items():
        lines.extend([
            f"### `{mk}`（`{pblk['zh_condition']}` vs `{pblk['en_condition']}`）",
            "",
            "| 赛道 | Q1 帕累托占优 | Q2 省量掉质 (>0.1) | Q3 不掉分但更长 | Q4 更长且掉分 | UNPAIRED (单侧全截断) |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ])
        qnt = pblk["quadrants_non_truncated"]
        ordered_trks = [t for t in TRACK_ORDER if t in qnt] + (["ALL"] if "ALL" in qnt else [])
        for trk in ordered_trks:
            qd = qnt[trk]
            cells = []
            for qk, _ in q_labels:
                tids = qd.get(qk) or []
                cells.append(f"**{len(tids)}**: `{','.join(tids)}`" if tids else "0")
            lines.append(f"| `{trk}` | " + " | ".join(cells) + " |")
        lines.append("")

    lines.extend([
        "---",
        "",
        "## 六、报表 4：单因子语言效应 vs 同组自然分叉敏感性检查",
        "",
    ])
    for mk, sblk in rep["report_4_bifurcation_sensitivity"].items():
        lines.extend([
            f"### `{mk}` — 状态：**`{sblk['status']}`**（跨臂不合规/分叉总轨迹数：`{sblk['total_non_compliant_runs']}`）",
            "",
            "| 指标（非截断） | ITT 效应 (K / Δ / p) | Per-Protocol 合规子集 (K / Δ / p) | As-Treated 实得语言 (K / Δ / p) |",
            "| :--- | :-: | :-: | :-: |",
        ])
        for mkey, triple in sblk["effect_sensitivity_itt_vs_pp_vs_at"].items():
            def _cell(d: dict[str, Any]) -> str:
                if d.get("k_tasks", 0) == 0:
                    return "—"
                return f"K={d['k_tasks']} / `{_fmt(d['diff_mean'], 3)}` / p={_fmt(d['p_two_sided'], 4)}"
            lines.append(
                f"| `{mkey}` | {_cell(triple['itt_nt'])} | {_cell(triple['per_protocol_nt'])} | {_cell(triple['as_treated_nt'])} |"
            )
        lines.append("")

    r6 = rep.get("report_6_density_subgroup_and_compliance") or {}
    r6_models = r6.get("by_model") or {}
    if r6_models:
        lines.extend([
            "---",
            "",
            "## 七、报表 6：预注册密度分组（`cjk_dense` vs `symbol_dense`）与 ZH 合规分叉分析",
            "",
        ])
        for mk, mblk in r6_models.items():
            lines.extend([
                f"### `{mk}`（`{mblk['zh_condition']}` vs `{mblk['en_condition']}`）",
                "",
                "| 密度分组 | 独立题数 K | 纯中文合规 (n / %) | Token-0 漂英 | 早漂 (<0.5) / 非中文 | 口径 | 思考 Tok Δ% (中位 Δ / 精确 p) | 得分 Δ (精确 p) | 帕累托 (Q1/Q2/Q3/Q4/U) |",
                "| :--- | -: | :-: | :-: | :-: | :--- | :-: | :-: | :-: |",
            ])
            for sg, sgd in mblk["subgroups"].items():
                cb = sgd["compliance_breakdown"]
                pure_s = f"{cb['pure_zh_count']} ({_fmt_pct_rate(cb['pure_zh_rate'])})"
                t0_s = f"{cb['token0_en_count']} ({_fmt_pct_rate(cb['token0_en_rate'])})"
                ed_s = f"{cb['early_drifted_en_count']} ({_fmt_pct_rate(cb['early_drifted_en_rate'])})"
                cohort_specs = (
                    ("itt_nt", "ITT 非截断", "itt_nt"),
                    ("as_treated_pure_zh_nt", "As-Treated 纯中文", "as_treated_pure_zh_nt"),
                    ("as_treated_drifted_en_nt", "Token-0/早漂 EN", "as_treated_drifted_en_nt"),
                )
                for tkey, clbl, pkey in cohort_specs:
                    tl = sgd["task_level_tests"][tkey]
                    tok_t = tl["thinking_tokens"]
                    sc_t = tl["score"]
                    pq = sgd["pareto_quadrants"][pkey]["counts"]
                    if tok_t.get("k_tasks", 0) == 0 and sc_t.get("k_tasks", 0) == 0:
                        tok_cell = "—"
                        sc_cell = "—"
                    else:
                        tok_cell = (
                            f"`{_fmt(tok_t.get('rel_pct'), 1, '%')}` "
                            f"(med `{_fmt(tok_t.get('median_diff'), 0)}`, {tok_t.get('perm_method','—')} p=`{_fmt(tok_t.get('p_two_sided'), 4)}`)"
                        )
                        sc_cell = f"`{_fmt(sc_t.get('diff_mean'), 2)}` (p=`{_fmt(sc_t.get('p_two_sided'), 4)}`)"
                    pq_s = (
                        f"{pq['Q1_PARETO_DOMINANT']}/{pq['Q2_SHORTER_BUT_QUALITY_LOSS']}/"
                        f"{pq['Q3_SAME_OR_BETTER_BUT_LONGER']}/{pq['Q4_LONGER_AND_QUALITY_LOSS']}/{pq['UNPAIRED']}"
                    )
                    lines.append(
                        f"| `{sg}` | {sgd['k_tasks']} | {pure_s} | {t0_s} | {ed_s} | {clbl} | {tok_cell} | {sc_cell} | `{pq_s}` |"
                    )
            inter = mblk.get("density_interaction")
            if inter:
                lines.append("")
                lines.append(
                    f"- **密度交互摘要**：`cjk_dense` (K={inter['cjk_dense_k']}) vs `symbol_dense` (K={inter['symbol_dense_k']}) — "
                    f"纯中文合规率差 `{_fmt(inter['pure_zh_compliance_gap_pp'], 1, 'pp')}`，"
                    f"ITT 非截断思考 Token 相对变化 `cjk_dense={_fmt(inter['itt_nt_tok_rel_pct']['cjk_dense'], 1, '%')}` vs "
                    f"`symbol_dense={_fmt(inter['itt_nt_tok_rel_pct']['symbol_dense'], 1, '%')}`，"
                    f"非截断 Q1 占优题数 `{inter['pareto_q1_counts_nt']['cjk_dense']}` vs `{inter['pareto_q1_counts_nt']['symbol_dense']}`。"
                )
            lines.append("")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Comprehensive Self-Test (`--self-test`)
# ---------------------------------------------------------------------------


def run_self_test() -> None:
    print("=== CoT-Lang-Bench v5 Stats Engine Self-Test ===", flush=True)

    # Test 1 & 2: Exact analytical p-value + pseudo-replication immunity
    tiny_a = [{"task_id": f"t{i}", "v": 10.0 + i} for i in range(4)]
    tiny_b = [{"task_id": f"t{i}", "v": 8.0 + i} for i in range(4)]
    res_exact = task_level_paired_test(tiny_a, tiny_b, lambda r: r["v"], n_perm=500, n_boot=500)
    assert res_exact["perm_method"] == "exact" and res_exact["perm_count"] == 16
    assert abs(res_exact["p_two_sided"] - 0.125) < 1e-6
    res_rep5 = task_level_paired_test(tiny_a * 5, tiny_b * 5, lambda r: r["v"], n_perm=500, n_boot=500)
    assert res_rep5["k_tasks"] == 4 and res_rep5["n_runs_a"] == 20
    assert abs(res_rep5["p_two_sided"] - 0.125) < 1e-6
    print("[PASS 1/5] Exact 2^K sign-flip permutation (p=0.125) & pseudo-replication immunity OK", flush=True)

    # Test 3: Synthesize 30-task v5 dataset (math, code, audit) x 2 models x 2 conditions x 2 reps = 240 runs
    rng = random.Random(20261207)
    synth_records: list[dict[str, Any]] = []
    for mk, (zh_c, en_c), has_lp in (
        ("deepseek-flash-high", ("V5_ZH_Protocol", "V5_EN_Protocol"), True),
        ("minimax-m4-high", ("V5_ZH_Protocol_MM", "V5_EN_Protocol_MM"), False),
    ):
        for trk in TRACK_ORDER:
            for idx in range(1, 11):
                tid = f"v5_{trk}_{idx:02d}"
                base_tok = 18000 if trk == "math" else (14000 if trk == "code" else 11000)
                base_pass = (idx <= 5)  # 50% EN baseline -> inside [30%, 65%] frontier window!
                for cond, tgt in ((en_c, "en"), (zh_c, "zh")):
                    for rep in (1, 2):
                        is_trunc = (cond == en_c and trk == "code" and idx in (9, 10) and rep == 1)
                        is_drifted = (cond == zh_c and trk == "math" and idx in (9, 10) and rep == 2)
                        q2_drop = (cond == zh_c and trk == "audit" and idx == 8)
                        q3_longer = (cond == zh_c and trk == "code" and idx == 7)
                        q4_worse = (cond == zh_c and trk == "math" and idx == 8)

                        if is_trunc:
                            sc, passed, th_tok = 0.0, False, 65536
                        elif q2_drop:
                            sc, passed = 5.5, False
                            th_tok = int(base_tok * 0.72)
                        elif q3_longer:
                            sc, passed = 7.5, False
                            th_tok = int(base_tok * 1.15)
                        elif q4_worse:
                            sc, passed = 6.0, False
                            th_tok = int(base_tok * 1.12)
                        else:
                            sc = 10.0 if base_pass else 7.5
                            passed = base_pass
                            mult = 0.72 if tgt == "zh" else 1.00
                            th_tok = int(base_tok * mult + rng.randint(-150, 150))

                        dom_lang = "en" if is_drifted else tgt
                        early_pos = 0.18 if is_drifted else None
                        ent = (0.46 if dom_lang == "zh" else 0.74) + rng.uniform(-0.03, 0.03) if has_lp else None
                        code_share = 0.12 + rng.uniform(0.0, 0.04) if trk == "code" else 0.01
                        synth_records.append({
                            "schema_version": 5,
                            "run_id": f"{mk}__{tid}__{cond}__r{rep}",
                            "task_id": tid,
                            "track": trk,
                            "model_key": mk,
                            "condition": cond,
                            "cot_target": tgt,
                            "rep": rep,
                            "ok": True,
                            "terminal": True,
                            "error": None,
                            "finish_reason": "length" if is_trunc else "stop",
                            "is_truncated": is_trunc,
                            "is_empty_answer": is_trunc,
                            "score": sc,
                            "passed": passed,
                            "pass1_score": sc * 0.8,
                            "pass2_score": sc * 0.2,
                            "passed_cases": 10 if passed else 7,
                            "total_cases": 10,
                            "input_tokens": 2600,
                            "thinking_tokens": th_tok,
                            "output_tokens": th_tok + (0 if is_trunc else 900),
                            "thinking_utf8_bytes": int(th_tok * (3.1 if dom_lang == "zh" else 4.2)),
                            "cache_read_tokens": 2000,
                            "cache_hit_ratio": 0.7692,
                            "elapsed_s": round(th_tok / 180.0, 2),
                            "cot_zh_raw": 0.92 if dom_lang == "zh" else 0.04,
                            "cot_zh_clean": 0.95 if dom_lang == "zh" else 0.03,
                            "dominant_cot_lang": dom_lang,
                            "early_drift_pos": early_pos,
                            "any_drift": is_drifted,
                            "answer_zh_clean": 0.99 if not is_trunc else None,
                            "cot_code_share": round(code_share, 4),
                            "cot_draft_rewrites": 2 if trk == "code" else 0,
                            "t0_p_zh": (0.96 if dom_lang == "zh" else 0.002) if has_lp else None,
                            "mean_entropy_bits": round(ent, 4) if ent is not None else None,
                            "chosen_nll": round(ent * 0.8, 4) if ent is not None else None,
                            "decile_entropy": {f"d{d}": round(ent, 4) for d in range(10)} if ent is not None else None,
                            "decile_p_zh": {f"d{d}": (0.95 if dom_lang == "zh" else 0.02) for d in range(10)} if has_lp else None,
                        })

    with tempfile.TemporaryDirectory(prefix="cot_v5_stats_test_") as td:
        jp = Path(td) / "synth_v5.jsonl"
        with open(jp, "w", encoding="utf-8") as f:
            for r in synth_records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

        rep = analyze_v5([jp], n_perm=2000, n_boot=2000)
        assert rep["schema_version"] == 5 and rep["protocol_version"] == "v2.2"
        assert set(rep["report_2_itt_vs_nontruncated"]["deepseek-flash-high"]["by_track"].keys()) == {"math", "code", "audit", "ALL"}

        r1_itt = rep["report_1_itt_vs_as_treated"]["itt"]
        r1_at = rep["report_1_itt_vs_as_treated"]["as_treated"]
        ds_zh_itt = r1_itt["deepseek-flash-high__V5_ZH_Protocol"]
        assert ds_zh_itt["n"] == 60 and ds_zh_itt["early_drift_count"] == 2
        assert r1_at["deepseek-flash-high__dom_zh"]["n"] == 58
        assert r1_at["deepseek-flash-high__dom_en"]["n"] == 62
        print("[PASS 2/5] Report 1 (ITT vs As-Treated) & Report 2 (math/code/audit/ALL dual scope) OK", flush=True)

        ds_r3 = rep["report_3_task_level_clustered"]["deepseek-flash-high"]
        assert ds_r3["non_truncated"]["thinking_tokens"]["k_tasks"] == 30
        assert ds_r3["non_truncated"]["thinking_tokens"]["rel_pct"] < -20.0
        assert ds_r3["non_truncated"]["mean_entropy_bits"]["diff_mean"] < -0.20
        cp = ds_r3["co_primary_endpoint"]
        assert cp["quality_non_inferiority"]["passes_primary_score_ni"] is True
        assert cp["matched_quality_net_compression"]["matched_quality_task_count"] == 28
        hv = rep["hypotheses_verdict"]["deepseek-flash-high"]
        assert hv["H1_whitebox_entropy_drop"]["verdict"] == "SUPPORTED"
        assert hv["H2_nontrunc_thinking_compression"]["verdict"] == "SUPPORTED"
        assert hv["H4_frontier_discrimination_and_code_telemetry"]["verdict"] == "IN_FRONTIER_WINDOW_30_65"

        ds_r4 = rep["report_4_bifurcation_sensitivity"]["deepseek-flash-high"]
        assert ds_r4["total_non_compliant_runs"] == 2
        assert ds_r4["within_arm_bifurcation"]["V5_ZH_Protocol"]["drifted_task_ids"] == ["v5_math_09", "v5_math_10"]
        print("[PASS 3/5] Report 3 (K=30 Task-Level + Co-Primary + H1~H4) & Report 4 (Bifurcation) OK", flush=True)

        ds_p = rep["report_5_pareto_quadrants"]["deepseek-flash-high"]
        q_all = ds_p["quadrants_non_truncated"]["ALL"]
        assert q_all["Q2_SHORTER_BUT_QUALITY_LOSS"] == ["v5_audit_08"]
        assert q_all["Q3_SAME_OR_BETTER_BUT_LONGER"] == ["v5_code_07"]
        assert q_all["Q4_LONGER_AND_QUALITY_LOSS"] == ["v5_math_08"]
        assert len(q_all["Q1_PARETO_DOMINANT"]) == 27

        md = render_markdown_v5(rep)
        assert "CoT-Lang-Bench v5" in md and "math" in md and "code" in md and "audit" in md
        assert "报表 1" in md and "报表 2" in md and "报表 3" in md and "报表 4" in md and "报表 5" in md
        print("[PASS 4/5] Report 5 (Pareto 4-Quadrant + Markdown render) OK", flush=True)

        # Test 5: Report 6 on synthetic 24-task balanced formal dataset (12 cjk_dense + 12 symbol_dense)
        formal_manifest: list[dict[str, Any]] = []
        formal_specs = (
            [("math", f"v5_math_{i:02d}", "symbol_dense") for i in range(4, 12)]
            + [("code", f"v5_code_{i:02d}", "symbol_dense") for i in range(4, 8)]
            + [("code", f"v5_code_{i:02d}", "cjk_dense") for i in range(8, 12)]
            + [("audit", f"v5_audit_{i:02d}", "cjk_dense") for i in range(4, 12)]
        )
        for trk, tid, dg in formal_specs:
            formal_manifest.append({"id": tid, "track": trk, "density_group": dg})
        manifest_path = Path(td) / "tasks_v5_formal.json"
        manifest_path.write_text(json.dumps(formal_manifest, ensure_ascii=False), encoding="utf-8")

        formal_recs: list[dict[str, Any]] = []
        for mk, (zh_c, en_c), has_lp in (
            ("deepseek-flash-high", ("V5_ZH_Protocol", "V5_EN_Protocol"), True),
            ("minimax-m4-high", ("V5_ZH_Protocol_MM", "V5_EN_Protocol_MM"), False),
        ):
            for idx_t, (trk, tid, dg) in enumerate(formal_specs):
                base_tok = 32000 if dg == "symbol_dense" else 24000
                base_pass = (idx_t % 2 == 0)
                for cond, tgt in ((en_c, "en"), (zh_c, "zh")):
                    for rep_i in (1, 2):
                        # In symbol_dense ZH: 2 tasks exhibit Token-0 EN defiance, 2 tasks early-drift EN (<0.5)
                        is_tok0 = (tgt == "zh" and dg == "symbol_dense" and tid in ("v5_math_04", "v5_math_05"))
                        is_early = (tgt == "zh" and dg == "symbol_dense" and tid in ("v5_code_04", "v5_code_05"))
                        # In cjk_dense ZH: 100% pure ZH compliance!
                        if tgt == "en":
                            dom_lang, init_lang, edp = "en", "en", None
                            th_tok = base_tok + rng.randint(-200, 200)
                            sc, passed = (10.0, True) if base_pass else (6.5, False)
                        elif is_tok0:
                            dom_lang, init_lang, edp = "en", "en", 0.0
                            # Conflict tax: slightly longer & slight quality dip
                            th_tok = int(base_tok * 1.12)
                            sc, passed = (8.0, False) if base_pass else (5.0, False)
                        elif is_early:
                            dom_lang, init_lang, edp = "en", "zh", 0.12
                            th_tok = int(base_tok * 1.08)
                            sc, passed = (10.0, True) if base_pass else (6.5, False)
                        else:
                            dom_lang, init_lang, edp = "zh", "zh", None
                            mult = 0.65 if dg == "cjk_dense" else 0.78
                            th_tok = int(base_tok * mult + rng.randint(-150, 150))
                            sc, passed = (10.0, True) if base_pass else (6.5, False)

                        ent = (0.44 if dom_lang == "zh" else 0.75) if has_lp else None
                        formal_recs.append({
                            "schema_version": 5,
                            "run_id": f"{mk}__{tid}__{cond}__r{rep_i}",
                            "task_id": tid,
                            "track": trk,
                            "model_key": mk,
                            "condition": cond,
                            "cot_target": tgt,
                            "rep": rep_i,
                            "ok": True,
                            "terminal": True,
                            "error": None,
                            "finish_reason": "stop",
                            "is_truncated": False,
                            "is_empty_answer": False,
                            "score": sc,
                            "passed": passed,
                            "pass1_score": sc * 0.8,
                            "pass2_score": sc * 0.2,
                            "passed_cases": 10 if passed else 6,
                            "total_cases": 10,
                            "input_tokens": 3500,
                            "thinking_tokens": th_tok,
                            "output_tokens": th_tok + 800,
                            "thinking_utf8_bytes": int(th_tok * (3.0 if dom_lang == "zh" else 4.2)),
                            "cache_read_tokens": 2800,
                            "cache_hit_ratio": 0.8,
                            "elapsed_s": round(th_tok / 160.0, 2),
                            "cot_zh_raw": 0.91 if dom_lang == "zh" else 0.04,
                            "cot_zh_clean": 0.96 if dom_lang == "zh" else 0.03,
                            "dominant_cot_lang": dom_lang,
                            "initial_cot_lang": init_lang,
                            "early_drift_pos": edp,
                            "any_drift": (is_tok0 or is_early),
                            "answer_zh_clean": 0.99,
                            "cot_code_share": 0.10 if trk == "code" else 0.01,
                            "cot_draft_rewrites": 1 if trk == "code" else 0,
                            "t0_p_zh": (0.95 if init_lang == "zh" else 0.01) if has_lp else None,
                            "mean_entropy_bits": ent,
                            "chosen_nll": round(ent * 0.8, 4) if ent is not None else None,
                            "decile_entropy": {f"d{d}": ent for d in range(10)} if ent is not None else None,
                            "decile_p_zh": {f"d{d}": (0.95 if dom_lang == "zh" else 0.02) for d in range(10)} if has_lp else None,
                        })

        fjp = Path(td) / "synth_v5_formal.jsonl"
        with open(fjp, "w", encoding="utf-8") as f:
            for r in formal_recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

        frep = analyze_v5([fjp], n_perm=2000, n_boot=2000, tasks_file=manifest_path)
        r6 = frep["report_6_density_subgroup_and_compliance"]
        assert r6["density_groups_present"] == ["cjk_dense", "symbol_dense"]
        assert r6["mapped_task_count"] == 24
        for mk in ("deepseek-flash-high", "minimax-m4-high"):
            m6 = r6["by_model"][mk]
            cjk = m6["subgroups"]["cjk_dense"]
            sym = m6["subgroups"]["symbol_dense"]
            assert cjk["k_tasks"] == 12 and sym["k_tasks"] == 12
            assert cjk["compliance_breakdown"]["pure_zh_count"] == 24 and cjk["compliance_breakdown"]["pure_zh_rate"] == 1.0
            assert sym["compliance_breakdown"]["pure_zh_count"] == 16
            assert sym["compliance_breakdown"]["token0_en_count"] == 4
            assert sym["compliance_breakdown"]["early_drifted_en_count"] == 4
            assert sym["compliance_breakdown"]["drifted_total_count"] == 8
            # Exact 2^12 = 4096 permutation for both K=12 subgroups!
            cjk_tok = cjk["task_level_tests"]["itt_nt"]["thinking_tokens"]
            sym_tok = sym["task_level_tests"]["itt_nt"]["thinking_tokens"]
            assert cjk_tok["perm_method"] == "exact" and cjk_tok["perm_count"] == 4096
            assert sym_tok["perm_method"] == "exact" and sym_tok["perm_count"] == 4096
            assert cjk_tok["rel_pct"] < -30.0 and cjk_tok["p_two_sided"] < 0.001
            # Drifted tasks show conflict tax (>0% tokens, <0 score)
            sym_drift_tok = sym["task_level_tests"]["as_treated_drifted_en_nt"]["thinking_tokens"]
            assert sym_drift_tok["k_tasks"] == 4 and sym_drift_tok["perm_method"] == "exact"
            assert sym_drift_tok["rel_pct"] > 5.0
            # Pareto Q1..Q4 sums to 12 in each subgroup
            cjk_pq = cjk["pareto_quadrants"]["itt_nt"]["counts"]
            sym_pq = sym["pareto_quadrants"]["itt_nt"]["counts"]
            assert sum(cjk_pq.values()) == 12 and cjk_pq["Q1_PARETO_DOMINANT"] == 12
            assert sum(sym_pq.values()) == 12
            assert sym_pq["Q1_PARETO_DOMINANT"] == 8
            assert sym_pq["Q3_SAME_OR_BETTER_BUT_LONGER"] == 2
            assert sym_pq["Q4_LONGER_AND_QUALITY_LOSS"] == 2
            assert m6["density_interaction"]["pure_zh_compliance_gap_pp"] > 30.0

        fmd = render_markdown_v5(frep)
        assert "报表 6" in fmd and "cjk_dense" in fmd and "symbol_dense" in fmd
        print("[PASS 5/5] Report 6 (24-task balanced cjk_dense/symbol_dense exact 2^12 perm + compliance bifurcation + Pareto) OK", flush=True)

    print("=== ALL 5/5 V5 STATS ENGINE SELF-TESTS PASSED ===", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="CoT-Lang-Bench v5 Task-Level Statistical & Pareto Analyzer")
    ap.add_argument("jsonl", nargs="*", help="One or more v5 *.jsonl run files")
    ap.add_argument("--tasks-file", default="", help="Optional path to task manifest JSON (e.g. benchmarks/v5/tasks_v5_formal.json) for density_group mapping")
    ap.add_argument("--zh-cond", default="", help="Optional explicit ZH condition name")
    ap.add_argument("--en-cond", default="", help="Optional explicit EN condition name")
    ap.add_argument("--perms", type=int, default=DEFAULT_N_PERM, help="Monte-Carlo permutations when K > 14 (default 10000)")
    ap.add_argument("--boots", type=int, default=DEFAULT_N_BOOT, help="Task-Level cluster bootstrap reps (default 10000)")
    ap.add_argument("--out-json", default="", help="Write full structured JSON report to this path")
    ap.add_argument("--out-md", default="", help="Write full Markdown report to this path")
    ap.add_argument("--self-test", action="store_true", help="Run built-in 30-task synthetic v5 self-test")
    args = ap.parse_args()

    if args.self_test:
        run_self_test()
        return

    if not args.jsonl:
        ap.error("Provide one or more v5 *.jsonl paths, or run with --self-test")

    report = analyze_v5(
        args.jsonl,
        zh_cond=args.zh_cond,
        en_cond=args.en_cond,
        n_perm=args.perms,
        n_boot=args.boots,
        tasks_file=args.tasks_file or None,
    )
    md = render_markdown_v5(report)

    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[written] JSON -> {p}", flush=True)
    if args.out_md:
        p = Path(args.out_md)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")
        print(f"[written] Markdown -> {p}", flush=True)

    print(md)


if __name__ == "__main__":
    main()
