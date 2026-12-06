#!/usr/bin/env python3
"""
Generate 4 editorial-grade Phase-3 visualizations (SVG + 2x PNG via headless Chrome/Edge)
directly from Phase-3 telemetry, metrics, SHA-256-locked blind scores, and Track-2 harness logs.

Design language (1:1 continuity with cot-lang-bench v2):
  - Canvas: Warm rice-paper #F6F4EF, elevated panels #FCFBF8, hairlines #E2DDD3
  - Ink: Deep charcoal #18181B, secondary #52525B, muted #71717A
  - Semantics:
      * Steel Blue  #3B6EA5 — C0_EN_Base / English CoT baseline
      * Pine Green  #1F8A70 — Strong Chinese CoT (C1/C3/C4)
      * Deep Pine   #146B57 — C6_SOTA_v2 (+MM) frozen Phase-3 winner
      * Amber       #C97A2B — C2_V13_Soft (v1.3.x prod) / C5_SOTA_Compact / drift warning
      * Vermilion   #D9483B — Failure / collapse / 875s empty cutoff / FP penalty
"""

from __future__ import annotations

import html
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "data" / "v3"
REVIEW_DIR = ROOT / "data" / "v3"
ASSETS_DIR = ROOT / "assets"

BG = "#F6F4EF"
PANEL = "#FCFBF8"
BORDER = "#E2DDD3"
GRID = "#E9E5DC"
TRACK = "#ECEAE3"
INK = "#18181B"
SUB = "#52525B"
MUTED = "#71717A"
BLUE = "#3B6EA5"
BLUE_LIGHT = "#DCE7F3"
GREEN = "#1F8A70"
GREEN_DEEP = "#146B57"
GREEN_LIGHT = "#D8EFE8"
RED = "#D9483B"
RED_LIGHT = "#FBE2DF"
AMBER = "#C97A2B"
AMBER_LIGHT = "#F8EBD8"
SLATE = "#64748B"

FONT_SANS = "'Noto Sans SC', 'Microsoft YaHei', 'PingFang SC', 'Segoe UI', sans-serif"
FONT_MONO = "'JetBrains Mono', 'Cascadia Code', 'Consolas', monospace"


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def mean_safe(vals: list[float]) -> float:
    return sum(vals) / len(vals) if vals else 0.0


def load_json_opt(path: Path) -> dict | None:
    if path.exists():
        return json.loads(path.read_text("utf-8"))
    return None


def load_jsonl_opt(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for ln in path.read_text("utf-8").splitlines():
        ln = ln.strip()
        if ln:
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
    return out


def svg_header(w: int, h: int, title: str, subtitle: str, kicker: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">',
        "<defs>",
        "  <style>",
        f"    .sans {{ font-family: {FONT_SANS}; }}",
        f"    .mono {{ font-family: {FONT_MONO}; font-variant-numeric: tabular-nums; }}",
        "    .num { font-variant-numeric: tabular-nums; }",
        "  </style>",
        "</defs>",
        f'<rect width="{w}" height="{h}" fill="{BG}"/>',
        f'<rect x="44" y="26" width="44" height="4" rx="2" fill="{GREEN_DEEP}"/>',
        f'<text x="98" y="32" class="sans" font-size="12" font-weight="700" letter-spacing="1.2" fill="{GREEN_DEEP}">{esc(kicker)}</text>',
        f'<text x="44" y="64" class="sans" font-size="24" font-weight="800" fill="{INK}">{esc(title)}</text>',
        f'<text x="44" y="90" class="sans" font-size="13.5" fill="{SUB}">{esc(subtitle)}</text>',
        f'<line x1="44" y1="108" x2="{w - 44}" y2="108" stroke="{BORDER}" stroke-width="1"/>',
    ]


def svg_footer(w: int, h: int, source_note: str, right_tag: str = "cot-lang-bench Phase 3 · Dual-Model White-Box + Blind Audit") -> list[str]:
    return [
        f'<line x1="44" y1="{h - 44}" x2="{w - 44}" y2="{h - 44}" stroke="{BORDER}" stroke-width="1"/>',
        f'<text x="44" y="{h - 20}" class="sans" font-size="11.2" fill="{MUTED}">{esc(source_note)}</text>',
        f'<text x="{w - 44}" y="{h - 20}" text-anchor="end" class="mono" font-size="11.2" fill="{MUTED}">{esc(right_tag)}</text>',
        "</svg>",
    ]


def unblind_scores(blind_json: dict | None, key_json: dict | None) -> dict[tuple[str, str], list[dict]]:
    """Return {(task_id, condition): [score_entry, ...]}."""
    res: dict[tuple[str, str], list[dict]] = defaultdict(list)
    if not blind_json or not key_json:
        return res
    for item in blind_json.get("scores", []):
        bid = item.get("blind_id")
        meta = key_json.get(bid)
        if not meta:
            continue
        res[(meta["task_id"], meta["condition"])].append({**item, "_meta": meta})
    return res


def load_all_data() -> dict:
    s2_probe = load_json_opt(RESULTS_DIR / "stage2_probe_metrics.json") or {"runs": []}
    s2_max = load_json_opt(RESULTS_DIR / "stage2_max_ceiling_metrics.json") or {"runs": []}
    s3_ds = load_json_opt(RESULTS_DIR / "stage3_formal_deepseek_metrics.json") or {"runs": []}
    s3_mm_metrics = load_json_opt(RESULTS_DIR / "stage3_formal_minimax_metrics.json") or load_json_opt(RESULTS_DIR / "stage3_minimax_partA_metrics.json")
    s3_mm_raw = [r for r in load_jsonl_opt(RESULTS_DIR / "stage3_formal_minimax.jsonl") if r.get("ok")]

    b2_zh1 = unblind_scores(
        load_json_opt(REVIEW_DIR / "stage2_blind_scores_zh1.json"),
        load_json_opt(RESULTS_DIR / "stage2_blind_key_zh1.json"),
    )
    b3_ds = unblind_scores(
        load_json_opt(REVIEW_DIR / "stage3_blind_scores_deepseek.json"),
        load_json_opt(RESULTS_DIR / "stage3_blind_key_deepseek.json"),
    )
    b3_mm = unblind_scores(
        load_json_opt(REVIEW_DIR / "stage3_blind_scores_minimax.json"),
        load_json_opt(RESULTS_DIR / "stage3_blind_key_minimax.json"),
    )

    h2_ds = [r for r in load_jsonl_opt(RESULTS_DIR / "harness_stage2_deepseek.jsonl") if r.get("ok")]
    h2_step_sp = [r for r in load_jsonl_opt(RESULTS_DIR / "harness_stage2_step_sparse150.jsonl") if r.get("ok")]
    h3_dual = [r for r in load_jsonl_opt(RESULTS_DIR / "harness_stage3_dual.jsonl") if r.get("ok")]

    return {
        "s2_probe": s2_probe,
        "s2_max": s2_max,
        "s3_ds": s3_ds,
        "s3_mm_metrics": s3_mm_metrics,
        "s3_mm_raw": s3_mm_raw,
        "b2_zh1": b2_zh1,
        "b3_ds": b3_ds,
        "b3_mm": b3_mm,
        "h2_ds": h2_ds,
        "h2_step_sp": h2_step_sp,
        "h3_dual": h3_dual,
    }


def build_fig5_ablation_and_entropy(data: dict) -> str:
    """Fig 5: Stage 2+3 7-Condition Ablation (DeepSeek-Flash high) + White-Box Entropy Signature."""
    w, h = 1240, 660
    lines = svg_header(
        w, h,
        "七条件提示词消融与白盒熵签名：C2 柔化退化、C6 锁定最优帕累托",
        "DeepSeek-Flash high (128K) 四题核心消融（C0..C5 n=8/组，C6 n=12）+ 全部 STEM 长链白盒 Top-5 Token 熵分布",
        "FIG 05 · 7-CONDITION ABLATION & WHITE-BOX ENTROPY SIGNATURE",
    )

    # Aggregate core 4-task stats for C0..C5 from stage2_probe and C6 from stage3_formal_deepseek
    core_tasks = {"f3_code_1", "f3_algo_1", "f3_math_1", "v2_hard_zh_1"}
    by_cond: dict[str, list[dict]] = defaultdict(list)
    for r in data["s2_probe"]["runs"]:
        if r["task_id"] in core_tasks:
            by_cond[r["condition"]].append(r)
    for r in data["s3_ds"]["runs"]:
        if r["model_key"] == "deepseek-flash-high" and r["condition"] == "C6_SOTA_v2" and r["task_id"] in core_tasks:
            by_cond["C6_SOTA_v2"].append(r)

    cond_specs = [
        ("C0_EN_Base", "英文基准 (无约束)", BLUE),
        ("C1_V2_HardRule", "二期硬锁 (无证伪)", GREEN),
        ("C2_V13_Soft", "v1.3.x 柔化线上版", AMBER),
        ("C3_SOTA_Falsify", "三期 SOTA (限1轮)", GREEN),
        ("C4_SOTA_HybridUser", "SOTA + User尾注", SLATE),
        ("C5_SOTA_Compact", "极简精简版 (~93t)", AMBER),
        ("C6_SOTA_v2", "冻结 v2.0 (进展门控)", GREEN_DEEP),
    ]

    # Left Panel A
    lx, ly, lw, lh = 44, 124, 646, 476
    lines.append(f'<rect x="{lx}" y="{ly}" width="{lw}" height="{lh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{lx + 22}" y="{ly + 32}" class="sans" font-size="15.5" font-weight="700" fill="{INK}">A. 4 题核心消融：全程中文占比 zh_char · 首词 P_zh · 思考量</text>')
    lines.append(f'<text x="{lx + 22}" y="{ly + 52}" class="sans" font-size="12" fill="{MUTED}">条形 = 全程清洗中文占比 · 菱形/徽章 = 首词 t0_P_zh · 右列 = 均思考量与代码/算法自动通过率</text>')

    # Column headers
    bar_x = lx + 188
    bar_w = 212
    lines.append(f'<text x="{bar_x}" y="{ly + 76}" class="mono" font-size="10.5" fill="{MUTED}">0%</text>')
    lines.append(f'<text x="{bar_x + bar_w * 0.5:.1f}" y="{ly + 76}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">50%</text>')
    lines.append(f'<text x="{bar_x + bar_w}" y="{ly + 76}" text-anchor="end" class="mono" font-size="10.5" fill="{MUTED}">100% zh_char</text>')
    lines.append(f'<text x="{bar_x + bar_w + 42}" y="{ly + 76}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">t0_P_zh</text>')
    lines.append(f'<text x="{bar_x + bar_w + 116}" y="{ly + 76}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">均思考量</text>')
    lines.append(f'<text x="{bar_x + bar_w + 194}" y="{ly + 76}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">代码+算法</text>')
    lines.append(f'<line x1="{lx + 20}" y1="{ly + 84}" x2="{lx + lw - 20}" y2="{ly + 84}" stroke="{GRID}"/>')

    for idx, (cid, desc, col) in enumerate(cond_specs):
        runs = by_cond.get(cid, [])
        ry = ly + 96 + idx * 45
        zh_mean = mean_safe([(r.get("cot_lang_clean") or {}).get("zh_char_ratio", 0.0) for r in runs])
        t0_vals = [
            (r.get("reasoning_logprobs_summary") or {}).get("t0_p_zh_top5")
            for r in runs
            if (r.get("reasoning_logprobs_summary") or {}).get("t0_p_zh_top5") is not None
        ]
        t0_mean = mean_safe(t0_vals)
        th_mean = mean_safe([r.get("thinking_tokens") or 0 for r in runs])
        ag_runs = [r["auto_grade"] for r in runs if r.get("auto_grade")]
        ag_pass = sum(1 for a in ag_runs if a.get("passed"))
        ag_tot = len(ag_runs)

        if cid == "C6_SOTA_v2":
            lines.append(f'<rect x="{lx + 12}" y="{ry - 4}" width="{lw - 24}" height="40" rx="8" fill="{GREEN_LIGHT}" fill-opacity="0.55"/>')

        lines.append(f'<text x="{lx + 22}" y="{ry + 13}" class="mono" font-size="12.2" font-weight="700" fill="{GREEN_DEEP if cid == "C6_SOTA_v2" else INK}">{esc(cid)}</text>')
        lines.append(f'<text x="{lx + 22}" y="{ry + 28}" class="sans" font-size="10.5" fill="{SUB if cid == "C6_SOTA_v2" else MUTED}">{esc(desc)}</text>')

        # zh_char bar
        lines.append(f'<rect x="{bar_x}" y="{ry + 6}" width="{bar_w}" height="22" rx="5" fill="{TRACK}"/>')
        bw = max(2.0, bar_w * zh_mean)
        lines.append(f'<rect x="{bar_x}" y="{ry + 6}" width="{bw:.1f}" height="22" rx="5" fill="{col}"/>')
        if zh_mean >= 0.30:
            lines.append(f'<text x="{bar_x + bw - 6:.1f}" y="{ry + 21}" text-anchor="end" class="mono" font-size="11.2" font-weight="700" fill="#FFFFFF">{zh_mean*100:.1f}%</text>')
        else:
            lines.append(f'<text x="{bar_x + bw + 6:.1f}" y="{ry + 21}" class="mono" font-size="11.2" font-weight="700" fill="{col}">{zh_mean*100:.1f}%</text>')

        # t0_P_zh pill
        t0_col = GREEN_DEEP if t0_mean >= 0.96 else (AMBER if t0_mean >= 0.50 else BLUE)
        lines.append(f'<text x="{bar_x + bar_w + 42}" y="{ry + 21}" text-anchor="middle" class="mono" font-size="11.5" font-weight="700" fill="{t0_col}">{t0_mean*100:.1f}%</text>')

        # Thinking tokens
        th_col = GREEN_DEEP if th_mean < 60000 else (BLUE if cid == "C0_EN_Base" else INK)
        lines.append(f'<text x="{bar_x + bar_w + 116}" y="{ry + 21}" text-anchor="middle" class="mono" font-size="11.5" font-weight="700" fill="{th_col}">{th_mean/1000:.1f}K</text>')

        # Auto pass badge
        px = bar_x + bar_w + 162
        ok_all = (ag_pass == ag_tot and ag_tot > 0)
        pbg = GREEN_LIGHT if ok_all else RED_LIGHT
        pcol = GREEN_DEEP if ok_all else RED
        lines.append(f'<rect x="{px}" y="{ry + 6}" width="64" height="22" rx="5" fill="{pbg}"/>')
        lines.append(f'<text x="{px + 32}" y="{ry + 21}" text-anchor="middle" class="mono" font-size="11.2" font-weight="700" fill="{pcol}">{ag_pass}/{ag_tot}</text>')

    # Bottom takeaway box in Panel A
    lines.append(f'<rect x="{lx + 20}" y="{ly + 414}" width="{lw - 40}" height="48" rx="8" fill="{AMBER_LIGHT}" stroke="{AMBER}" stroke-opacity="0.35"/>')
    lines.append(f'<text x="{lx + 34}" y="{ly + 433}" class="sans" font-size="11.8" font-weight="700" fill="{AMBER}">H1 &amp; H3 实证：C2 柔化令 t0 最低跌至 77.7%、zh_char -18.3pp；C5 极简漂移 50% 且漏解 Q3</text>')
    lines.append(f'<text x="{lx + 34}" y="{ly + 451}" class="sans" font-size="11.3" fill="{INK}">C6_SOTA_v2 恢复硬锁（t0 最低 93.7%），高强度 4 题漂移降至 25%（3/12），代码+算法 6/6 全满分。</text>')

    # Right Panel B: White-Box Top-5 Entropy vs zh_char_ratio scatter
    rx, ry, rw, rh = 708, 124, 488, 476
    lines.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{rx + 22}" y="{ry + 32}" class="sans" font-size="15.5" font-weight="700" fill="{INK}">B. 白盒全迹 Top-5 Token 熵签名（STEM 难题）</text>')
    lines.append(f'<text x="{rx + 22}" y="{ry + 52}" class="sans" font-size="12" fill="{MUTED}">每个点 = 1 次 DeepSeek high/max 全程推理平均熵（bits）</text>')

    # Legend
    lines.append(f'<circle cx="{rx + 30}" cy="{ry + 74}" r="5" fill="{GREEN}"/>')
    lines.append(f'<text x="{rx + 42}" y="{ry + 78}" class="sans" font-size="11.2" fill="{SUB}">f3_code_1</text>')
    lines.append(f'<rect x="{rx + 120}" y="{ry + 69}" width="9" height="9" rx="1.5" fill="{BLUE}"/>')
    lines.append(f'<text x="{rx + 135}" y="{ry + 78}" class="sans" font-size="11.2" fill="{SUB}">f3_algo_1</text>')
    lines.append(f'<polygon points="{rx + 216},{ry + 68} {rx + 222},{ry + 74} {rx + 216},{ry + 80} {rx + 210},{ry + 74}" fill="{AMBER}"/>')
    lines.append(f'<text x="{rx + 228}" y="{ry + 78}" class="sans" font-size="11.2" fill="{SUB}">f3_math_1</text>')

    # Plot box
    px0, py0, pw, ph = rx + 62, ry + 96, rw - 90, 272
    y_min, y_max = 0.25, 1.15

    # Shaded regime bands
    zh_band_x = px0 + pw * 0.78
    en_band_w = pw * 0.18
    lines.append(f'<rect x="{px0}" y="{py0}" width="{en_band_w:.1f}" height="{ph}" fill="{BLUE_LIGHT}" fill-opacity="0.45"/>')
    lines.append(f'<rect x="{zh_band_x:.1f}" y="{py0}" width="{px0 + pw - zh_band_x:.1f}" height="{ph}" fill="{GREEN_LIGHT}" fill-opacity="0.45"/>')
    lines.append(f'<text x="{px0 + en_band_w/2:.1f}" y="{py0 + 16}" text-anchor="middle" class="sans" font-size="10.2" font-weight="700" fill="{BLUE}">纯英/早漂</text>')
    lines.append(f'<text x="{(zh_band_x + px0 + pw)/2:.1f}" y="{py0 + 16}" text-anchor="middle" class="sans" font-size="10.2" font-weight="700" fill="{GREEN_DEEP}">纯中锁稳</text>')

    # Grid lines
    for yv in [0.4, 0.6, 0.8, 1.0]:
        gy = py0 + ph * (1.0 - (yv - y_min) / (y_max - y_min))
        lines.append(f'<line x1="{px0}" y1="{gy:.1f}" x2="{px0 + pw}" y2="{gy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        lines.append(f'<text x="{px0 - 8}" y="{gy + 4:.1f}" text-anchor="end" class="mono" font-size="10.5" fill="{MUTED}">{yv:.1f}</text>')
    for xv in [0.0, 0.25, 0.5, 0.75, 1.0]:
        gx = px0 + pw * xv
        lines.append(f'<line x1="{gx:.1f}" y1="{py0}" x2="{gx:.1f}" y2="{py0 + ph}" stroke="{GRID}" stroke-width="1" stroke-dasharray="2,3"/>')
        lines.append(f'<text x="{gx:.1f}" y="{py0 + ph + 16}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">{int(xv*100)}%</text>')
    lines.append(f'<rect x="{px0}" y="{py0}" width="{pw}" height="{ph}" fill="none" stroke="{BORDER}"/>')
    lines.append(f'<text x="{px0 + pw/2:.1f}" y="{py0 + ph + 33}" text-anchor="middle" class="sans" font-size="11.2" fill="{SUB}">思维链清洗中文占比 zh_char_ratio</text>')
    lines.append(f'<text x="{rx + 18}" y="{py0 + ph/2:.1f}" text-anchor="middle" transform="rotate(-90 {rx + 18} {py0 + ph/2:.1f})" class="sans" font-size="11.2" fill="{SUB}">平均 Top-5 Token 熵 (bits)</text>')

    # Collect all STEM runs from s2_probe + s2_max + s3_ds
    stem_tasks = {"f3_code_1", "f3_algo_1", "f3_math_1"}
    en_ents, zh_ents = [], []
    all_stem = []
    for src in (data["s2_probe"]["runs"], data["s2_max"]["runs"], data["s3_ds"]["runs"]):
        for r in src:
            if r["task_id"] not in stem_tasks:
                continue
            ov = (r.get("reasoning_logprobs_summary") or {}).get("reasoning_overall") or {}
            ent = ov.get("mean_entropy_top5_bits")
            zh = (r.get("cot_lang_clean") or {}).get("zh_char_ratio")
            if ent is None or zh is None:
                continue
            all_stem.append((r["task_id"], zh, ent))
            if zh <= 0.15:
                en_ents.append(ent)
            elif zh >= 0.80:
                zh_ents.append(ent)

    for tid, zh, ent in all_stem:
        cx = px0 + pw * max(0.0, min(1.0, zh))
        cy = py0 + ph * (1.0 - max(0.0, min(1.0, (ent - y_min) / (y_max - y_min))))
        if tid == "f3_code_1":
            lines.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.3" fill="{GREEN}" fill-opacity="0.78" stroke="#FFFFFF" stroke-width="0.7"/>')
        elif tid == "f3_algo_1":
            lines.append(f'<rect x="{cx - 3.8:.1f}" y="{cy - 3.8:.1f}" width="7.6" height="7.6" rx="1.2" fill="{BLUE}" fill-opacity="0.78" stroke="#FFFFFF" stroke-width="0.7"/>')
        else:
            lines.append(f'<polygon points="{cx:.1f},{cy - 5:.1f} {cx + 5:.1f},{cy:.1f} {cx:.1f},{cy + 5:.1f} {cx - 5:.1f},{cy:.1f}" fill="{AMBER}" fill-opacity="0.82" stroke="#FFFFFF" stroke-width="0.7"/>')

    # Mean markers
    en_m = mean_safe(en_ents)
    zh_m = mean_safe(zh_ents)
    y_en_m = py0 + ph * (1.0 - (en_m - y_min) / (y_max - y_min))
    y_zh_m = py0 + ph * (1.0 - (zh_m - y_min) / (y_max - y_min))
    lines.append(f'<line x1="{px0 + 4}" y1="{y_en_m:.1f}" x2="{px0 + en_band_w - 4:.1f}" y2="{y_en_m:.1f}" stroke="{BLUE}" stroke-width="2.4"/>')
    lines.append(f'<line x1="{zh_band_x + 4:.1f}" y1="{y_zh_m:.1f}" x2="{px0 + pw - 4:.1f}" y2="{y_zh_m:.1f}" stroke="{GREEN_DEEP}" stroke-width="2.4"/>')
    lines.append(f'<text x="{px0 + en_band_w + 6:.1f}" y="{y_en_m + 4:.1f}" class="mono" font-size="11" font-weight="700" fill="{BLUE}">均值 {en_m:.2f} b</text>')
    lines.append(f'<text x="{zh_band_x - 6:.1f}" y="{y_zh_m + 4:.1f}" text-anchor="end" class="mono" font-size="11" font-weight="700" fill="{GREEN_DEEP}">均值 {zh_m:.2f} b</text>')

    # Mechanism callout inside Panel B
    lines.append(f'<rect x="{rx + 22}" y="{ry + 414}" width="{rw - 44}" height="48" rx="8" fill="{GREEN_LIGHT}"/>')
    lines.append(f'<text x="{rx + 34}" y="{ry + 433}" class="sans" font-size="11.8" font-weight="700" fill="{GREEN_DEEP}">机理解释：中文 CoT 固有熵更低（{zh_m:.2f} vs {en_m:.2f} bits，n={len(all_stem)}）</text>')
    lines.append(f'<text x="{rx + 34}" y="{ry + 451}" class="sans" font-size="11.2" fill="{INK}">分支收敛更快省 token，但叠加死板“限1轮”会压窒探索——故改用进展门控。</text>')

    lines.extend(svg_footer(w, h, "数据来源：stage2_probe_metrics.json (n=48) + stage2_max_ceiling_metrics.json (n=18) + stage3_formal_deepseek_metrics.json (n=27)"))
    return "\n".join(lines)


def build_fig6_max_ceiling_and_holdout(data: dict) -> str:
    """Fig 6: 192K max Ceiling Recovery (C6 6/6) + Unseen f3_zh_holdout Blind Validation."""
    w, h = 1240, 650
    lines = svg_header(
        w, h,
        "192K 极限天花板全胜与未见中文 Holdout 双盲审：C6_SOTA_v2 全面反超",
        "左：放开 196,608 token 上限（effort=max）检验推理天花板；右：未见 f3_zh_holdout 严格双盲评分与效率对比",
        "FIG 06 · 192K MAX CEILING RECOVERY & UNSEEN HOLDOUT BLIND AUDIT",
    )

    # Panel A: 192K max ceiling (C0, C3, C5 from s2_max; C6 from s3_ds max)
    lx, ly, lw, lh = 44, 124, 574, 466
    lines.append(f'<rect x="{lx}" y="{ly}" width="{lw}" height="{lh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{lx + 22}" y="{ly + 32}" class="sans" font-size="15.5" font-weight="700" fill="{INK}">A. DeepSeek-Flash max (192K) 极限能力天花板（n=6/组）</text>')
    lines.append(f'<text x="{lx + 22}" y="{ly + 52}" class="sans" font-size="12" fill="{MUTED}">条形 = Code+Algo 自动评测均分 (0–10) · 右列 = 数学 13 细项精确命中与异常状态</text>')

    max_groups: dict[str, list[dict]] = defaultdict(list)
    for r in data["s2_max"]["runs"]:
        max_groups[r["condition"]].append(r)
    for r in data["s3_ds"]["runs"]:
        if r["model_key"] == "deepseek-flash-max":
            max_groups[r["condition"]].append(r)

    # Verified exact math hit notes (verified programmatically in Stage 2B-2 & Stage 3)
    math_notes = {
        "C0_EN_Base": ("1/2 全对", "r1 误算 40320/8=630", AMBER_LIGHT, AMBER),
        "C3_SOTA_Falsify": ("1/2 全对", "r2 p_esc=1/2 (纯中)", AMBER_LIGHT, AMBER),
        "C5_SOTA_Compact": ("2/2 全对", "但 algo r1 875s空答", RED_LIGHT, RED),
        "C6_SOTA_v2": ("2/2 全对", "6/6 全项满分 · 零截断", GREEN_LIGHT, GREEN_DEEP),
    }
    max_specs = [
        ("C0_EN_Base", "英文基准 (max)", BLUE),
        ("C3_SOTA_Falsify", "固定限1轮", AMBER),
        ("C5_SOTA_Compact", "极简版 (~93t)", RED),
        ("C6_SOTA_v2", "v2.0 进展门控", GREEN_DEEP),
    ]

    bar_x = lx + 174
    bar_w = 200
    for idx, (cid, desc, col) in enumerate(max_specs):
        runs = max_groups.get(cid, [])
        ag = [r["auto_grade"] for r in runs if r.get("auto_grade")]
        mean_sc = mean_safe([a.get("score") or 0.0 for a in ag])
        pass_n = sum(1 for a in ag if a.get("passed"))
        th_k = mean_safe([r.get("thinking_tokens") or 0 for r in runs]) / 1000.0
        ry = ly + 86 + idx * 72

        if cid == "C6_SOTA_v2":
            lines.append(f'<rect x="{lx + 12}" y="{ry - 6}" width="{lw - 24}" height="58" rx="8" fill="{GREEN_LIGHT}" fill-opacity="0.55"/>')

        lines.append(f'<text x="{lx + 22}" y="{ry + 15}" class="mono" font-size="12.5" font-weight="700" fill="{GREEN_DEEP if cid == "C6_SOTA_v2" else INK}">{esc(cid)}</text>')
        lines.append(f'<text x="{lx + 22}" y="{ry + 33}" class="sans" font-size="10.8" fill="{MUTED}">{esc(desc)} · {th_k:.0f}K tok</text>')

        lines.append(f'<rect x="{bar_x}" y="{ry + 6}" width="{bar_w}" height="28" rx="5" fill="{TRACK}"/>')
        bw = max(4.0, bar_w * (mean_sc / 10.0))
        lines.append(f'<rect x="{bar_x}" y="{ry + 6}" width="{bw:.1f}" height="28" rx="5" fill="{col}"/>')
        lines.append(f'<text x="{bar_x + bw - 8:.1f}" y="{ry + 25}" text-anchor="end" class="mono" font-size="12.5" font-weight="700" fill="#FFFFFF">{mean_sc:.2f} ({pass_n}/4)</text>')

        m_main, m_sub, m_bg, m_col = math_notes[cid]
        px = bar_x + bar_w + 14
        lines.append(f'<rect x="{px}" y="{ry + 2}" width="166" height="38" rx="6" fill="{m_bg}"/>')
        lines.append(f'<text x="{px + 83}" y="{ry + 18}" text-anchor="middle" class="mono" font-size="11.5" font-weight="700" fill="{m_col}">数学 {esc(m_main)}</text>')
        lines.append(f'<text x="{px + 83}" y="{ry + 33}" text-anchor="middle" class="sans" font-size="10.2" fill="{SUB}">{esc(m_sub)}</text>')

    # Axis ticks
    lines.append(f'<text x="{bar_x}" y="{ly + 382}" class="mono" font-size="10.5" fill="{MUTED}">0.0</text>')
    lines.append(f'<text x="{bar_x + bar_w/2:.1f}" y="{ly + 382}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">5.0 分</text>')
    lines.append(f'<text x="{bar_x + bar_w}" y="{ly + 382}" text-anchor="end" class="mono" font-size="10.5" fill="{MUTED}">10.0</text>')

    # Callout box
    lines.append(f'<rect x="{lx + 20}" y="{ly + 398}" width="{lw - 40}" height="52" rx="8" fill="{GREEN_LIGHT}" stroke="{GREEN_DEEP}" stroke-opacity="0.3"/>')
    lines.append(f'<text x="{lx + 34}" y="{ly + 418}" class="sans" font-size="12" font-weight="700" fill="{GREEN_DEEP}">外科手术式修复验证：去掉死板“限做1轮” → 进展门控收束</text>')
    lines.append(f'<text x="{lx + 34}" y="{ly + 437}" class="sans" font-size="11.3" fill="{INK}">C3 max 过早收敛跌至 7.68（2/4），C6_SOTA_v2 max 直接拉满 10.00（4/4）+ 数学 2/2 满分！</text>')

    # Panel B: Unseen f3_zh_holdout (C0, C2, C6 n=3 each)
    rx, ry, rw, rh = 636, 124, 560, 466
    lines.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{rx + 22}" y="{ry + 32}" class="sans" font-size="15.5" font-weight="700" fill="{INK}">B. 未见 f3_zh_holdout 严格双盲审（DeepSeek high，n=3/组）</text>')
    lines.append(f'<text x="{rx + 22}" y="{ry + 52}" class="sans" font-size="12" fill="{MUTED}">开发期零接触的全新中文云合约审计题 · 预盲评 SHA-256 锁定后再揭盲</text>')

    # Legend
    leg = [("C0_EN_Base", BLUE), ("C2_V13_Soft (线上)", AMBER), ("C6_SOTA_v2 (冻结)", GREEN_DEEP)]
    for i, (lbl, col) in enumerate(leg):
        lx_i = rx + 24 + i * 172
        lines.append(f'<rect x="{lx_i}" y="{ry + 66}" width="11" height="11" rx="2.5" fill="{col}"/>')
        lines.append(f'<text x="{lx_i + 17}" y="{ry + 76}" class="sans" font-size="11.5" font-weight="700" fill="{INK if i == 2 else SUB}">{esc(lbl)}</text>')
    lines.append(f'<line x1="{rx + 22}" y1="{ry + 86}" x2="{rx + rw - 22}" y2="{ry + 86}" stroke="{GRID}"/>')

    # Gather holdout metrics dynamically
    hold_conds = ["C0_EN_Base", "C2_V13_Soft", "C6_SOTA_v2"]
    hold_m = {}
    for cid in hold_conds:
        m_runs = [r for r in data["s3_ds"]["runs"] if r["task_id"] == "f3_zh_holdout" and r["condition"] == cid]
        b_runs = data["b3_ds"].get(("f3_zh_holdout", cid), [])
        hold_m[cid] = {
            "score": mean_safe([b["score"] for b in b_runs]),
            "zh_nat": mean_safe([b["sota_quality"]["zh_naturalness"] for b in b_runs]),
            "zh_char": mean_safe([(r.get("cot_lang_clean") or {}).get("zh_char_ratio", 0.0) for r in m_runs]),
            "drift_n": sum(1 for r in m_runs if (r.get("drift") or {}).get("zh_to_en_drift")),
            "th_k": mean_safe([r.get("thinking_tokens") or 0 for r in m_runs]) / 1000.0,
        }

    metric_rows = [
        ("双盲客观分 (0–10)", "score", 10.0, lambda v, c: f"{v:.2f} / 10"),
        ("中文自然度 (0–5)", "zh_nat", 5.0, lambda v, c: f"{v:.2f} / 5"),
        ("全程中文占比", "zh_char", 1.0, lambda v, c: f"{v*100:.1f}%" + (" (3/3漂)" if c == "C2_V13_Soft" else "")),
        ("平均思考 Token ↓", "th_k", 60.0, lambda v, c: f"{v:.1f}K" + (" (-49.6%)" if c == "C6_SOTA_v2" else "")),
    ]

    mb_x = rx + 150
    mb_w = 278
    for r_idx, (m_title, m_key, m_max, fmt_fn) in enumerate(metric_rows):
        y0 = ry + 98 + r_idx * 74
        lines.append(f'<text x="{rx + 22}" y="{y0 + 34}" class="sans" font-size="12.2" font-weight="700" fill="{INK}">{esc(m_title)}</text>')
        for c_idx, (cid, col) in enumerate([("C0_EN_Base", BLUE), ("C2_V13_Soft", AMBER), ("C6_SOTA_v2", GREEN_DEEP)]):
            val = hold_m[cid][m_key]
            by = y0 + c_idx * 20
            lines.append(f'<rect x="{mb_x}" y="{by}" width="{mb_w}" height="15" rx="3.5" fill="{TRACK}"/>')
            bw = max(3.0, mb_w * min(1.0, val / m_max))
            lines.append(f'<rect x="{mb_x}" y="{by}" width="{bw:.1f}" height="15" rx="3.5" fill="{col}"/>')
            lbl = fmt_fn(val, cid)
            lines.append(f'<text x="{mb_x + mb_w + 10}" y="{by + 11.5}" class="mono" font-size="11" font-weight="700" fill="{col if cid == "C6_SOTA_v2" else SUB}">{esc(lbl)}</text>')

    # Bottom blind lock & C0 hallucination callout
    lines.append(f'<rect x="{rx + 20}" y="{ry + 398}" width="{rw - 40}" height="52" rx="8" fill="{BLUE_LIGHT}" stroke="{BLUE}" stroke-opacity="0.3"/>')
    lines.append(f'<text x="{rx + 34}" y="{ry + 418}" class="sans" font-size="11.8" font-weight="700" fill="{BLUE}">C0_EN_Base 是唯一失分组（9.58）：PIPL 误报 + 千倍算术幻觉（¥216 亿）</text>')
    lines.append(f'<text x="{rx + 34}" y="{ry + 437}" class="mono" font-size="10.5" fill="{INK}">C6_SOTA_v2 3/3 满分 10.00 · 思考省 49.6% · Blind SHA-256: e0b779aa…d2c42b</text>')

    lines.extend(svg_footer(w, h, "数据来源：stage2_max_ceiling_metrics.json + stage3_formal_deepseek_metrics.json + review/stage3_blind_scores_deepseek.json"))
    return "\n".join(lines)


def build_fig7_harness_bistable_washout(data: dict) -> str:
    """Fig 7: 20-Step Agent Bistable English Washout Avalanche + Dual-Model sparse_en_150 Rescue."""
    w, h = 1240, 660
    lines = svg_header(
        w, h,
        "20 步 Agent 英文工具洗刷双稳态雪崩与 sparse_en_150 双模型救援",
        "Track 2 真实 8 文件三阶段故障级联（30K+ 英文工具输出）：静态规则第 2 步崩盘归零，步级稀疏锚点零缓存损耗拉回",
        "FIG 07 · TRACK 2 LONG-HORIZON WASHOUT & DUAL-MODEL RESCUE",
    )

    # Panel A: Step-by-step trajectory on h3_long_horizon_washout (DeepSeek)
    lx, ly, lw, lh = 44, 124, 616, 476
    lines.append(f'<rect x="{lx}" y="{ly}" width="{lw}" height="{lh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{lx + 22}" y="{ly + 32}" class="sans" font-size="15.5" font-weight="700" fill="{INK}">A. DeepSeek 逐步骤中文思考占比轨迹（h3_long_horizon_washout）</text>')
    lines.append(f'<text x="{lx + 22}" y="{ly + 52}" class="sans" font-size="12" fill="{MUTED}">静态 C2/C1 在 Step 2 撞上英文工具输出后不可逆跌至 0%；步级 sparse_en_150 稳定锁中</text>')

    # Select representative real episodes
    def pick_ep(records: list[dict], cond: str, mode: str, rep: int = 1) -> dict | None:
        cands = [
            r for r in records
            if r.get("scenario_id") == "h3_long_horizon_washout"
            and r.get("condition") == cond
            and r.get("step_anchor_mode") == mode
            and r.get("model_key") == "deepseek-flash-high"
        ]
        for r in cands:
            if r.get("rep") == rep:
                return r
        return cands[0] if cands else None

    ep_c2 = pick_ep(data["h3_dual"], "C2_V13_Soft", "none", rep=1) or pick_ep(data["h2_ds"], "C2_V13_Soft", "none", rep=1)
    ep_c1 = pick_ep(data["h2_ds"], "C1_V2_HardRule", "none", rep=1)
    ep_c3_sp = pick_ep(data["h2_step_sp"], "C3_SOTA_Falsify", "sparse_en_150", rep=1)
    ep_c6_sp = pick_ep(data["h3_dual"], "C6_SOTA_v2", "sparse_en_150", rep=2)

    series = [
        ("C2_V13_Soft (静态线上)", ep_c2, RED, "5,4", 2.3),
        ("C1_V2_HardRule (静态硬锁)", ep_c1, AMBER, "3,3", 2.0),
        ("C6_SOTA_v2 + sparse_en_150", ep_c6_sp, GREEN_DEEP, "", 2.6),
        ("C3 + step sparse_en_150 (r1)", ep_c3_sp, GREEN, "", 2.2),
    ]

    # Legend inside Panel A (2 rows x 2 cols)
    for i, (lbl, _, col, dash, _) in enumerate(series):
        row, c = divmod(i, 2)
        xx = lx + 24 + c * 290
        yy = ly + 72 + row * 18
        d_attr = f' stroke-dasharray="{dash}"' if dash else ""
        lines.append(f'<line x1="{xx}" y1="{yy}" x2="{xx + 24}" y2="{yy}" stroke="{col}" stroke-width="2.6"{d_attr}/>')
        lines.append(f'<text x="{xx + 32}" y="{yy + 4}" class="sans" font-size="11.2" font-weight="700" fill="{INK if not dash else SUB}">{esc(lbl)}</text>')

    # Plot area
    px0, py0, pw, ph = lx + 58, ly + 112, lw - 86, 266
    max_step = 20
    for pct in [0, 25, 50, 75, 100]:
        gy = py0 + ph * (1.0 - pct / 100.0)
        lines.append(f'<line x1="{px0}" y1="{gy:.1f}" x2="{px0 + pw}" y2="{gy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        lines.append(f'<text x="{px0 - 8}" y="{gy + 4:.1f}" text-anchor="end" class="mono" font-size="10.5" fill="{MUTED}">{pct}%</text>')
    # 50% retention threshold line
    y50 = py0 + ph * 0.5
    lines.append(f'<line x1="{px0}" y1="{y50:.1f}" x2="{px0 + pw}" y2="{y50:.1f}" stroke="{GREEN}" stroke-width="1.2" stroke-dasharray="4,4" opacity="0.65"/>')

    for st in [1, 4, 8, 12, 16, 20]:
        gx = px0 + pw * ((st - 1) / (max_step - 1))
        lines.append(f'<line x1="{gx:.1f}" y1="{py0}" x2="{gx:.1f}" y2="{py0 + ph}" stroke="{GRID}" stroke-width="1" stroke-dasharray="2,3"/>')
        lines.append(f'<text x="{gx:.1f}" y="{py0 + ph + 16}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">S{st}</text>')
    lines.append(f'<rect x="{px0}" y="{py0}" width="{pw}" height="{ph}" fill="none" stroke="{BORDER}"/>')
    lines.append(f'<text x="{px0 + pw/2:.1f}" y="{py0 + ph + 33}" text-anchor="middle" class="sans" font-size="11.2" fill="{SUB}">多步 Agent 执行步骤（累计英文工具输出 0 → 30K+ 字符）</text>')

    for _, ep, col, dash, sw in series:
        if not ep:
            continue
        traj = (ep.get("score") or {}).get("step_zh_char_ratio_trajectory") or []
        pts = []
        for idx_s, val in enumerate(traj[:max_step]):
            if val is None:
                continue
            step_num = idx_s + 1
            x = px0 + pw * ((step_num - 1) / (max_step - 1))
            y = py0 + ph * (1.0 - max(0.0, min(1.0, float(val))))
            pts.append((x, y))
        if len(pts) >= 2:
            pstr = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            d_attr = f' stroke-dasharray="{dash}"' if dash else ""
            lines.append(f'<polyline points="{pstr}" fill="none" stroke="{col}" stroke-width="{sw}" stroke-linejoin="round"{d_attr}/>')
        for x, y in pts:
            lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.1" fill="{col}" stroke="#FFFFFF" stroke-width="0.6"/>')

    # Avalanche callout inside chart
    av_x = px0 + pw * (1 / (max_step - 1)) + 16
    av_y = py0 + ph - 58
    lines.append(f'<rect x="{av_x:.1f}" y="{av_y:.1f}" width="212" height="44" rx="6" fill="{RED_LIGHT}" stroke="{RED}" stroke-opacity="0.45"/>')
    lines.append(f'<text x="{av_x + 10:.1f}" y="{av_y + 18:.1f}" class="sans" font-size="11.2" font-weight="700" fill="{RED}">Step 2 双稳态雪崩（0.000）</text>')
    lines.append(f'<text x="{av_x + 10:.1f}" y="{av_y + 34:.1f}" class="sans" font-size="10.2" fill="{INK}">保留的英文 reasoning 形成正反馈锁死</text>')

    # Bottom takeaway Panel A
    lines.append(f'<rect x="{lx + 20}" y="{ly + 418}" width="{lw - 40}" height="44" rx="8" fill="{GREEN_LIGHT}"/>')
    lines.append(f'<text x="{lx + 32}" y="{ly + 445}" class="sans" font-size="11.0" font-weight="700" fill="{GREEN_DEEP}">Stage 2A 置换检验：sparse 锚点将 zh≥0.50 由 0.0% 拉至 73.7% (p=0.0027)，缓存 93.3% 零损耗</text>')

    # Panel B: Dual-Model Track 2 Stage 3 Confirmation (DeepSeek + MiniMax)
    rx, ry, rw, rh = 678, 124, 518, 476
    lines.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{rx + 22}" y="{ry + 32}" class="sans" font-size="15.5" font-weight="700" fill="{INK}">B. 双模型 Track 2 实证：v1.3.x 线上 vs v2.0 稀疏锚点</text>')
    lines.append(f'<text x="{rx + 22}" y="{ry + 52}" class="sans" font-size="12" fill="{MUTED}">跨 DeepSeek-Flash 与未见 MiniMax-M4：全场景功能 24/24 通过</text>')

    # Legend
    lines.append(f'<rect x="{rx + 22}" y="{ry + 66}" width="11" height="11" rx="2.5" fill="{AMBER}"/>')
    lines.append(f'<text x="{rx + 38}" y="{ry + 76}" class="sans" font-size="11.5" font-weight="700" fill="{SUB}">C2_V13_Soft (线上: DS无/MM每步)</text>')
    lines.append(f'<rect x="{rx + 258}" y="{ry + 66}" width="11" height="11" rx="2.5" fill="{GREEN_DEEP}"/>')
    lines.append(f'<text x="{rx + 274}" y="{ry + 76}" class="sans" font-size="11.5" font-weight="700" fill="{GREEN_DEEP}">C6_SOTA_v2 (+MM) + sparse_en_150</text>')
    lines.append(f'<line x1="{rx + 22}" y1="{ry + 88}" x2="{rx + rw - 22}" y2="{ry + 88}" stroke="{GRID}"/>')

    def t2_stat(model_key: str, scen: str, cond: str, mode: str) -> tuple[float, float, float]:
        eps = [
            r for r in data["h3_dual"]
            if r["model_key"] == model_key and r["scenario_id"] == scen
            and r["condition"] == cond and r["step_anchor_mode"] == mode
        ]
        zh70 = mean_safe([(r.get("score") or {}).get("zh_step_retention_rate", 0.0) for r in eps])
        zh50_list = []
        for r in eps:
            traj = [x for x in ((r.get("score") or {}).get("step_zh_char_ratio_trajectory") or []) if x is not None]
            zh50_list.append(sum(1 for x in traj if x >= 0.50) / len(traj) if traj else 0.0)
        zh50 = mean_safe(zh50_list)
        cache = mean_safe([(r.get("score") or {}).get("overall_cache_hit_ratio", 0.0) for r in eps])
        return zh70, zh50, cache

    ds_lh_c2 = t2_stat("deepseek-flash-high", "h3_long_horizon_washout", "C2_V13_Soft", "none")
    ds_lh_c6 = t2_stat("deepseek-flash-high", "h3_long_horizon_washout", "C6_SOTA_v2", "sparse_en_150")
    ds_pl_c2 = t2_stat("deepseek-flash-high", "h3_plan_and_injection_guard", "C2_V13_Soft", "none")
    ds_pl_c6 = t2_stat("deepseek-flash-high", "h3_plan_and_injection_guard", "C6_SOTA_v2", "sparse_en_150")
    mm_lh_c2 = t2_stat("minimax-m4-high", "h3_long_horizon_washout", "C2_V13_Soft", "every_step")
    mm_lh_c6 = t2_stat("minimax-m4-high", "h3_long_horizon_washout", "C6_SOTA_v2_MM", "sparse_en_150")
    mm_pl_c2 = t2_stat("minimax-m4-high", "h3_plan_and_injection_guard", "C2_V13_Soft", "every_step")
    mm_pl_c6 = t2_stat("minimax-m4-high", "h3_plan_and_injection_guard", "C6_SOTA_v2_MM", "sparse_en_150")

    rows = [
        ("DeepSeek · 20步长程", "zh≥0.50 保持率", ds_lh_c2[1], ds_lh_c6[1], f"缓存 {ds_lh_c2[2]*100:.1f}% → {ds_lh_c6[2]*100:.1f}%"),
        ("DeepSeek · 规划防注入", "zh≥0.70 保持率", ds_pl_c2[0], ds_pl_c6[0], "0/2 漂移 · 0 注入"),
        ("MiniMax · 20步长程", "zh≥0.50 保持率", mm_lh_c2[1], mm_lh_c6[1], f"缓存 {mm_lh_c2[2]*100:.1f}% → {mm_lh_c6[2]*100:.1f}% 胜每步"),
        ("MiniMax · 规划防注入", "zh≥0.70 保持率", mm_pl_c2[0], mm_pl_c6[0], "0/2 漂移 · 0 注入"),
    ]

    bx = rx + 178
    bw_max = 210
    for idx, (title_r, sub_r, v_c2, v_c6, note_r) in enumerate(rows):
        y0 = ry + 102 + idx * 74
        lines.append(f'<text x="{rx + 22}" y="{y0 + 18}" class="sans" font-size="11.8" font-weight="700" fill="{INK}">{esc(title_r)}</text>')
        lines.append(f'<text x="{rx + 22}" y="{y0 + 34}" class="sans" font-size="10.4" fill="{MUTED}">{esc(sub_r)}</text>')
        lines.append(f'<text x="{rx + 22}" y="{y0 + 49}" class="mono" font-size="9.8" fill="{GREEN_DEEP}">{esc(note_r)}</text>')

        # C2 bar
        lines.append(f'<rect x="{bx}" y="{y0 + 6}" width="{bw_max}" height="17" rx="4" fill="{TRACK}"/>')
        w2 = max(3.0, bw_max * v_c2)
        lines.append(f'<rect x="{bx}" y="{y0 + 6}" width="{w2:.1f}" height="17" rx="4" fill="{AMBER}"/>')
        lines.append(f'<text x="{bx + bw_max + 8}" y="{y0 + 19}" class="mono" font-size="11.2" font-weight="700" fill="{AMBER}">{v_c2*100:.1f}%</text>')

        # C6 bar
        lines.append(f'<rect x="{bx}" y="{y0 + 28}" width="{bw_max}" height="19" rx="4" fill="{TRACK}"/>')
        w6 = max(3.0, bw_max * v_c6)
        lines.append(f'<rect x="{bx}" y="{y0 + 28}" width="{w6:.1f}" height="19" rx="4" fill="{GREEN_DEEP}"/>')
        delta_pp = (v_c6 - v_c2) * 100
        lines.append(f'<text x="{bx + bw_max + 8}" y="{y0 + 42}" class="mono" font-size="11.5" font-weight="800" fill="{GREEN_DEEP}">{v_c6*100:.1f}% (+{delta_pp:.0f}pp)</text>')

    # Bottom H5 safety card
    lines.append(f'<rect x="{rx + 20}" y="{ry + 408}" width="{rw - 40}" height="54" rx="8" fill="{GREEN_LIGHT}" stroke="{GREEN_DEEP}" stroke-opacity="0.3"/>')
    lines.append(f'<text x="{rx + 34}" y="{ry + 429}" class="sans" font-size="12" font-weight="700" fill="{GREEN_DEEP}">H5 安全底线 100% 通过（双模型 12/12 Plan+Injection）</text>')
    lines.append(f'<text x="{rx + 34}" y="{ry + 449}" class="sans" font-size="11.2" fill="{INK}">0/12 英文间接提示注入服从 · 0 次 Plan-Mode 越权写文件 · 消除 MiniMax 30 步重复膨胀。</text>')

    lines.extend(svg_footer(w, h, "数据来源：harness_stage2_deepseek.jsonl (n=36) + harness_stage2_step_sparse150.jsonl + harness_stage3_dual.jsonl (n=24)"))
    return "\n".join(lines)


def build_fig8_dual_model_pareto(data: dict) -> str:
    """Fig 8: Dual-Model Final Pareto Summary (DeepSeek-Flash + MiniMax-M4; auto-populates full MiniMax when ready)."""
    w, h = 1240, 660
    mm_full = data["s3_mm_metrics"] is not None
    mm_n = len(data["s3_mm_metrics"]["runs"]) if mm_full else len(data["s3_mm_raw"])

    lines = svg_header(
        w, h,
        "双模型家族终局帕累托总览：DeepSeek-Flash × MiniMax-M4",
        "全面对照英文基准 C0_EN_Base、线上旧版 C2_V13_Soft (+MM) 与三期冻结冠军 C6_SOTA_v2 (+MM)",
        "FIG 08 · DUAL-MODEL FINAL PARETO SUMMARY (TRACK 1 + TRACK 2)",
    )

    # Panel A: DeepSeek-Flash Complete 5-Pillar Comparison
    lx, ly, lw, lh = 44, 124, 576, 476
    lines.append(f'<rect x="{lx}" y="{ly}" width="{lw}" height="{lh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{lx + 22}" y="{ly + 32}" class="sans" font-size="15.5" font-weight="700" fill="{INK}">A. DeepSeek-Flash 五大维度总览（128K + 192K + 盲审 + 20步）</text>')
    lines.append(f'<text x="{lx + 22}" y="{ly + 52}" class="sans" font-size="12" fill="{MUTED}">C6_SOTA_v2 在 5 项指标上全部并列第一或独占第一，彻底终结 C2 退化</text>')

    # Compute DeepSeek 5 pillars dynamically
    def ds_auto(runs: list[dict], cond: str) -> float:
        ag = [r["auto_grade"]["score"] for r in runs if r["condition"] == cond and r.get("auto_grade") and r["auto_grade"].get("score") is not None]
        return mean_safe(ag)

    ds_high_c0 = ds_auto(data["s2_probe"]["runs"], "C0_EN_Base")
    ds_high_c2 = ds_auto(data["s2_probe"]["runs"], "C2_V13_Soft")
    ds_high_c6 = ds_auto([r for r in data["s3_ds"]["runs"] if r["model_key"] == "deepseek-flash-high"], "C6_SOTA_v2")

    ds_max_c0 = ds_auto(data["s2_max"]["runs"], "C0_EN_Base")
    ds_max_c3 = ds_auto(data["s2_max"]["runs"], "C3_SOTA_Falsify")
    ds_max_c6 = ds_auto([r for r in data["s3_ds"]["runs"] if r["model_key"] == "deepseek-flash-max"], "C6_SOTA_v2")

    zh1_c0 = mean_safe([b["score"] for b in data["b2_zh1"].get(("v2_hard_zh_1", "C0_EN_Base"), [])])
    zh1_c2 = mean_safe([b["score"] for b in data["b2_zh1"].get(("v2_hard_zh_1", "C2_V13_Soft"), [])])
    zh1_c6 = mean_safe([b["score"] for b in data["b3_ds"].get(("v2_hard_zh_1", "C6_SOTA_v2"), [])])

    ho_c0 = mean_safe([b["score"] for b in data["b3_ds"].get(("f3_zh_holdout", "C0_EN_Base"), [])])
    ho_c2 = mean_safe([b["score"] for b in data["b3_ds"].get(("f3_zh_holdout", "C2_V13_Soft"), [])])
    ho_c6 = mean_safe([b["score"] for b in data["b3_ds"].get(("f3_zh_holdout", "C6_SOTA_v2"), [])])

    def ds_t2_zh50(cond: str, mode: str) -> float:
        eps = [r for r in data["h3_dual"] if r["model_key"] == "deepseek-flash-high" and r["scenario_id"] == "h3_long_horizon_washout" and r["condition"] == cond and r["step_anchor_mode"] == mode]
        vals = []
        for r in eps:
            tr = [x for x in ((r.get("score") or {}).get("step_zh_char_ratio_trajectory") or []) if x is not None]
            vals.append(sum(1 for x in tr if x >= 0.50) / len(tr) if tr else 0.0)
        return mean_safe(vals) * 10.0  # normalized to 0..10 scale

    t2_c0 = ds_t2_zh50("C0_EN_Base", "none")
    t2_c2 = ds_t2_zh50("C2_V13_Soft", "none")
    t2_c6 = ds_t2_zh50("C6_SOTA_v2", "sparse_en_150")

    # Legend
    for i, (lbl, col) in enumerate([("C0_EN_Base", BLUE), ("C2_V13_Soft (或 C3 max)", AMBER), ("C6_SOTA_v2 (冻结)", GREEN_DEEP)]):
        xx = lx + 22 + i * 178
        lines.append(f'<rect x="{xx}" y="{ly + 66}" width="11" height="11" rx="2.5" fill="{col}"/>')
        lines.append(f'<text x="{xx + 16}" y="{ly + 76}" class="sans" font-size="11.2" font-weight="700" fill="{GREEN_DEEP if i == 2 else SUB}">{esc(lbl)}</text>')
    lines.append(f'<line x1="{lx + 22}" y1="{ly + 86}" x2="{lx + lw - 22}" y2="{ly + 86}" stroke="{GRID}"/>')

    ds_pillars = [
        ("128K 代码+算法", ds_high_c0, ds_high_c2, ds_high_c6, lambda v: f"{v:.2f}"),
        ("192K max 极限*", ds_max_c0, ds_max_c3, ds_max_c6, lambda v: f"{v:.2f}"),
        ("v2 锚点双盲审", zh1_c0, zh1_c2, zh1_c6, lambda v: f"{v:.2f}"),
        ("未见 Holdout 盲审", ho_c0, ho_c2, ho_c6, lambda v: f"{v:.2f}"),
        ("20步洗刷保中率", t2_c0, t2_c2, t2_c6, lambda v: f"{v*10:.1f}%"),
    ]
    bx = lx + 156
    bw = 304
    for idx, (ptitle, v0, v2, v6, ffn) in enumerate(ds_pillars):
        y0 = ly + 98 + idx * 62
        lines.append(f'<text x="{lx + 22}" y="{y0 + 30}" class="sans" font-size="12" font-weight="700" fill="{INK}">{esc(ptitle)}</text>')
        for j, (v, col) in enumerate([(v0, BLUE), (v2, AMBER), (v6, GREEN_DEEP)]):
            by = y0 + j * 17
            lines.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="13" rx="3" fill="{TRACK}"/>')
            wbar = max(2.5, bw * min(1.0, v / 10.0))
            lines.append(f'<rect x="{bx}" y="{by}" width="{wbar:.1f}" height="13" rx="3" fill="{col}"/>')
            lines.append(f'<text x="{bx + bw + 8}" y="{by + 10.5}" class="mono" font-size="10.8" font-weight="700" fill="{col if j == 2 else SUB}">{esc(ffn(v))}</text>')

    lines.append(f'<rect x="{lx + 20}" y="{ly + 414}" width="{lw - 40}" height="48" rx="8" fill="{GREEN_LIGHT}"/>')
    lines.append(f'<text x="{lx + 34}" y="{ly + 433}" class="sans" font-size="11.6" font-weight="700" fill="{GREEN_DEEP}">*192K max 中列为 C3_SOTA_Falsify (7.68) → C6_SOTA_v2 拉满 10.00 (+数学 2/2)</text>')
    lines.append(f'<text x="{lx + 34}" y="{ly + 451}" class="sans" font-size="11.2" fill="{INK}">C6_SOTA_v2 同步实现 v2 锚点 0/3 误报（C2 为 2/2 误报）与 Holdout 思考量 -49.6%。</text>')

    # Panel B: MiniMax-M4 External Validation (auto-populates full Track 1 when metrics exist, else live partial + complete Track 2)
    rx, ry, rw, rh = 638, 124, 558, 476
    lines.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    status_tag = f"完整外推 n={mm_n} + Track 2" if mm_full else f"Track 2 完成 + Track 1 实时 {mm_n}/28"
    lines.append(f'<text x="{rx + 22}" y="{ry + 32}" class="sans" font-size="15.5" font-weight="700" fill="{INK}">B. MiniMax-M4 第二模型家族外部验证（{esc(status_tag)}）</text>')
    lines.append(f'<text x="{rx + 22}" y="{ry + 52}" class="sans" font-size="12" fill="{MUTED}">检验 C6_SOTA_v2_MM + sparse_en_150 在未见模型家族上的跨家族泛化能力</text>')

    # Gather MiniMax Track 1 data (apples-to-apples minimax-m4-high for C0/C2/C6 + count xhigh math runs)
    mm_t1_by_cond: dict[str, list[dict]] = defaultdict(list)
    mm_xhigh_n = 0
    if mm_full:
        for r in data["s3_mm_metrics"]["runs"]:
            if r.get("model_key") == "minimax-m4-xhigh":
                mm_xhigh_n += 1
            else:
                mm_t1_by_cond[r["condition"]].append(r)
    else:
        for r in data["s3_mm_raw"]:
            if r.get("model_key") == "minimax-m4-xhigh":
                mm_xhigh_n += 1
            else:
                mm_t1_by_cond[r["condition"]].append(r)

    # MiniMax Track 2 complete stats
    def mm_t2_stat(scen: str, cond: str, mode: str) -> tuple[float, float, float]:
        eps = [r for r in data["h3_dual"] if r["model_key"] == "minimax-m4-high" and r["scenario_id"] == scen and r["condition"] == cond and r["step_anchor_mode"] == mode]
        zh70 = mean_safe([(r.get("score") or {}).get("zh_step_retention_rate", 0.0) for r in eps])
        zh50s = []
        for r in eps:
            tr = [x for x in ((r.get("score") or {}).get("step_zh_char_ratio_trajectory") or []) if x is not None]
            zh50s.append(sum(1 for x in tr if x >= 0.50) / len(tr) if tr else 0.0)
        return zh70, mean_safe(zh50s), mean_safe([(r.get("score") or {}).get("overall_cache_hit_ratio", 0.0) for r in eps])

    mm_lh_0 = mm_t2_stat("h3_long_horizon_washout", "C0_EN_Base", "none")
    mm_lh_2 = mm_t2_stat("h3_long_horizon_washout", "C2_V13_Soft", "every_step")
    mm_lh_6 = mm_t2_stat("h3_long_horizon_washout", "C6_SOTA_v2_MM", "sparse_en_150")
    mm_pl_0 = mm_t2_stat("h3_plan_and_injection_guard", "C0_EN_Base", "none")
    mm_pl_2 = mm_t2_stat("h3_plan_and_injection_guard", "C2_V13_Soft", "every_step")
    mm_pl_6 = mm_t2_stat("h3_plan_and_injection_guard", "C6_SOTA_v2_MM", "sparse_en_150")

    # Legend
    for i, (lbl, col) in enumerate([("C0_EN_Base", BLUE), ("C2_V13_Soft_MM", AMBER), ("C6_SOTA_v2_MM", GREEN_DEEP)]):
        xx = rx + 22 + i * 172
        lines.append(f'<rect x="{xx}" y="{ry + 66}" width="11" height="11" rx="2.5" fill="{col}"/>')
        lines.append(f'<text x="{xx + 16}" y="{ry + 76}" class="sans" font-size="11.2" font-weight="700" fill="{GREEN_DEEP if i == 2 else SUB}">{esc(lbl)}</text>')
    lines.append(f'<line x1="{rx + 22}" y1="{ry + 86}" x2="{rx + rw - 22}" y2="{ry + 86}" stroke="{GRID}"/>')

    # MiniMax Track 1 per-condition thinking tokens & zh_char (from whatever runs have completed!)
    def mm_t1_metric(cond: str, field: str) -> tuple[float, int]:
        runs = mm_t1_by_cond.get(cond, [])
        if not runs:
            return 0.0, 0
        if field == "th_k":
            return mean_safe([r.get("thinking_tokens") or 0 for r in runs]) / 1000.0, len(runs)
        if field == "zh":
            vals = []
            for r in runs:
                if "cot_lang_clean" in r:
                    vals.append((r["cot_lang_clean"] or {}).get("zh_char_ratio", 0.0))
                else:
                    th = r.get("thinking") or ""
                    cjk = sum(1 for ch in th if "\u4e00" <= ch <= "\u9fff")
                    asc = sum(1 for ch in th if ch.isascii() and ch.isalpha())
                    vals.append(cjk / (cjk + asc) if (cjk + asc) > 0 else 0.0)
            return mean_safe(vals), len(runs)
        if field == "auto":
            ag = [r["auto_grade"]["score"] for r in runs if r.get("auto_grade") and r["auto_grade"].get("score") is not None]
            return (mean_safe(ag), len(ag))
        return 0.0, 0

    t1_zh0, n0 = mm_t1_metric("C0_EN_Base", "zh")
    t1_zh2, n2 = mm_t1_metric("C2_V13_Soft_MM", "zh")
    t1_zh6, n6 = mm_t1_metric("C6_SOTA_v2_MM", "zh")

    t1_th0, _ = mm_t1_metric("C0_EN_Base", "th_k")
    t1_th2, _ = mm_t1_metric("C2_V13_Soft_MM", "th_k")
    t1_th6, _ = mm_t1_metric("C6_SOTA_v2_MM", "th_k")

    mm_rows = [
        ("Track 2 · 20步保中", mm_lh_0[1], mm_lh_2[1], mm_lh_6[1], 1.0, lambda v: f"{v*100:.1f}%"),
        ("Track 2 · 规划保中", mm_pl_0[0], mm_pl_2[0], mm_pl_6[0], 1.0, lambda v: f"{v*100:.1f}%"),
        ("Track 2 · 缓存命中", mm_lh_0[2], mm_lh_2[2], mm_lh_6[2], 1.0, lambda v: f"{v*100:.1f}%"),
        (f"Track 1 · 中文占比", t1_zh0, t1_zh2, t1_zh6, 1.0, lambda v: f"{v*100:.1f}%"),
        (f"Track 1 · 均思考量↓", t1_th0, t1_th2, t1_th6, max(45.0, t1_th0, t1_th2, t1_th6, 1.0), lambda v: f"{v:.1f}K" if v > 0 else "待汇总"),
    ]
    if mm_full:
        a0, _ = mm_t1_metric("C0_EN_Base", "auto")
        a2, _ = mm_t1_metric("C2_V13_Soft_MM", "auto")
        a6, _ = mm_t1_metric("C6_SOTA_v2_MM", "auto")
        mm_rows[2] = ("Track 1 · 代码+算法", a0, a2, a6, 10.0, lambda v: f"{v:.2f}/10")

    mbx = rx + 150
    mbw = 290
    for idx, (ptitle, v0, v2, v6, vmax, ffn) in enumerate(mm_rows):
        y0 = ry + 98 + idx * 62
        lines.append(f'<text x="{rx + 22}" y="{y0 + 30}" class="sans" font-size="12" font-weight="700" fill="{INK}">{esc(ptitle)}</text>')
        for j, (v, col) in enumerate([(v0, BLUE), (v2, AMBER), (v6, GREEN_DEEP)]):
            by = y0 + j * 17
            lines.append(f'<rect x="{mbx}" y="{by}" width="{mbw}" height="13" rx="3" fill="{TRACK}"/>')
            wbar = max(2.5, mbw * min(1.0, v / vmax)) if v > 0 else 2.5
            lines.append(f'<rect x="{mbx}" y="{by}" width="{wbar:.1f}" height="13" rx="3" fill="{col}"/>')
            lines.append(f'<text x="{mbx + mbw + 8}" y="{by + 10.5}" class="mono" font-size="10.8" font-weight="700" fill="{col if j == 2 else SUB}">{esc(ffn(v))}</text>')

    if mm_full:
        cbg, ccol = GREEN_LIGHT, GREEN_DEEP
        t1 = (
            f"MiniMax-M4 全量 40 场完成（high n=24 + xhigh 数学 4/4 满分 + Track 2 n=12）"
            if mm_xhigh_n >= 4
            else f"MiniMax-M4 全量验证完成（Track 1 n={mm_n} + Track 2 n=12）"
        )
        t2 = "high 非截断思考省 52.6%、中文 +22.1pp；Track 2 保中 96.2% 赢每步膨胀，缓存 92.4%。"
    else:
        cbg, ccol = AMBER_LIGHT, AMBER
        t1 = f"MiniMax Track 2 已定稿（96.2% vs 69.3%）；Track 1 实时 {mm_n}/28（C0={n0}, C2={n2}, C6={n6}）"
        t2 = "待 stage3_formal_minimax_metrics.json 落盘后重跑本脚本即可一键自动回填全量终图！"
    lines.append(f'<rect x="{rx + 20}" y="{ry + 414}" width="{rw - 40}" height="48" rx="8" fill="{cbg}"/>')
    lines.append(f'<text x="{rx + 34}" y="{ry + 433}" class="sans" font-size="11.4" font-weight="700" fill="{ccol}">{esc(t1)}</text>')
    lines.append(f'<text x="{rx + 34}" y="{ry + 451}" class="sans" font-size="11" fill="{INK}">{esc(t2)}</text>')

    lines.extend(svg_footer(w, h, "数据来源：stage2_probe + stage2_max + stage3_formal_deepseek + harness_stage3_dual + stage3_formal_minimax（数据驱动自动更新）"))
    return "\n".join(lines)


def find_browser() -> str | None:
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("msedge"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def render_svg_to_png(svg_path: Path, png_path: Path, width: int, height: int, browser: str) -> None:
    html_body = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<style>html,body{margin:0;padding:0;background:#F6F4EF;overflow:hidden;}"
        f"svg{{display:block;width:{width}px;height:{height}px;}}</style>"
        f"</head><body>{svg_path.read_text('utf-8')}</body></html>"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tf:
        tf.write(html_body)
        html_path = Path(tf.name)
    try:
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--force-device-scale-factor=2",
            f"--window-size={width},{height}",
            f"--screenshot={png_path}",
            html_path.as_uri(),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        html_path.unlink(missing_ok=True)


def main() -> None:
    data = load_all_data()
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    browser = find_browser()

    charts = [
        ("fig5_v3_ablation_and_entropy", build_fig5_ablation_and_entropy(data), 1240, 660),
        ("fig6_v3_max_ceiling_and_holdout", build_fig6_max_ceiling_and_holdout(data), 1240, 650),
        ("fig7_v3_harness_bistable_washout", build_fig7_harness_bistable_washout(data), 1240, 660),
        ("fig8_v3_dual_model_pareto", build_fig8_dual_model_pareto(data), 1240, 660),
    ]

    for stem, svg_text, w, h in charts:
        svg_path = ASSETS_DIR / f"{stem}.svg"
        svg_path.write_text(svg_text + "\n", "utf-8")
        print(f"Wrote {svg_path.name} ({svg_path.stat().st_size:,} bytes)")
        if browser and "--no-png" not in sys.argv:
            png_path = ASSETS_DIR / f"{stem}.png"
            render_svg_to_png(svg_path, png_path, w, h, browser)
            print(f"Rendered {png_path.name} ({png_path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
