#!/usr/bin/env python3
"""
Generate 4 editorial-grade data visualizations (SVG + optional 2x PNG via headless Chrome/Edge)
directly from data/v2/stats_v2_out.json and data/v1/stats_out.json.

Design language:
  - Canvas: Warm rice-paper #F6F4EF, elevated panels #FCFBF8, hairlines #E2DDD3
  - Ink: Deep charcoal #18181B, secondary #52525B, muted #71717A
  - Semantics:
      * Steel Blue #3B6EA5  — English CoT / EN-Sys baseline
      * Pine Green #1F8A70  — Chinese CoT / ZH-SysRule / ZH-UserRule / ZH-Prime success
      * Vermilion  #D9483B  — 64k truncation wall / budget_exhaustion_loop / cross-turn leak
      * Amber      #C97A2B  — 50/50 critical transition (ZH-Context) / drift
"""

from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATS_V2_PATH = REPO_ROOT / "data" / "v2" / "stats_v2_out.json"
STATS_V1_PATH = REPO_ROOT / "data" / "v1" / "stats_out.json"
ASSETS_DIR = REPO_ROOT / "assets"

BG = "#F6F4EF"
PANEL = "#FCFBF8"
BORDER = "#E2DDD3"
GRID = "#E9E5DC"
INK = "#18181B"
SUB = "#52525B"
MUTED = "#71717A"
BLUE = "#3B6EA5"
BLUE_LIGHT = "#DCE7F3"
GREEN = "#1F8A70"
GREEN_LIGHT = "#D8EFE8"
RED = "#D9483B"
RED_LIGHT = "#FBE2DF"
AMBER = "#C97A2B"
AMBER_LIGHT = "#F8EBD8"

FONT_SANS = "'Noto Sans SC', 'Microsoft YaHei', 'PingFang SC', 'Segoe UI', sans-serif"
FONT_MONO = "'JetBrains Mono', 'Cascadia Code', 'Consolas', monospace"


def esc(text: str) -> str:
    return html.escape(str(text), quote=True)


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
        # Top editorial accent rule
        f'<rect x="44" y="28" width="44" height="4" rx="2" fill="{GREEN}"/>',
        f'<text x="98" y="34" class="sans" font-size="12" font-weight="700" letter-spacing="1.2" fill="{GREEN}">{esc(kicker)}</text>',
        f'<text x="44" y="68" class="sans" font-size="25" font-weight="800" fill="{INK}">{esc(title)}</text>',
        f'<text x="44" y="94" class="sans" font-size="14" fill="{SUB}">{esc(subtitle)}</text>',
        f'<line x1="44" y1="112" x2="{w - 44}" y2="112" stroke="{BORDER}" stroke-width="1"/>',
    ]


def svg_footer(w: int, h: int, source_note: str, right_tag: str = "cot-lang-bench · 181 Double-Blind Runs") -> list[str]:
    return [
        f'<line x1="44" y1="{h - 46}" x2="{w - 44}" y2="{h - 46}" stroke="{BORDER}" stroke-width="1"/>',
        f'<text x="44" y="{h - 22}" class="sans" font-size="11.5" fill="{MUTED}">{esc(source_note)}</text>',
        f'<text x="{w - 44}" y="{h - 22}" text-anchor="end" class="mono" font-size="11.5" fill="{MUTED}">{esc(right_tag)}</text>',
        "</svg>",
    ]


def build_fig1_logprobs(s2: dict) -> str:
    """Fig 1: DeepSeek White-Box First-Token Logprobs 3-Stage Phase Transition + Retention."""
    w, h = 1200, 620
    lines = svg_header(
        w, h,
        "DeepSeek 白盒首词概率三连相变：7.3% → 51.8% → 99.1%",
        "直接读取 DeepSeek-Flash reasoning 首 token top-5 logprobs（每组 n=16，4 题均衡），拆解「先验撬动」与「长链保中」两阶段机制",
        "FIG 01 · WHITE-BOX LOGPROBS PHASE TRANSITION",
    )

    conds = [
        ("EN-Sys", "英文系统提示（无规则）", BLUE),
        ("ZH-Context", "中文系统提示（无规则）", AMBER),
        ("ZH-SysRule", "中文系统提示 + 头尾规则", GREEN),
        ("ZH-UserRule", "中文系统提示 + 用户尾注", GREEN),
    ]
    lp = s2["deepseek_logprobs"]
    bmc = s2["by_model_cond"]

    # Left card: First-token P_zh vs P_en probability scale
    lx, ly, lw, lh = 44, 130, 620, 422
    lines.append(f'<rect x="{lx}" y="{ly}" width="{lw}" height="{lh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{lx + 24}" y="{ly + 34}" class="sans" font-size="16" font-weight="700" fill="{INK}">A. 思考首 Token 语种概率分布（Top-5 聚合）</text>')
    lines.append(f'<text x="{lx + 24}" y="{ly + 55}" class="sans" font-size="12.5" fill="{MUTED}">松绿 = 中文首词概率 P_zh · 钢蓝 = 英文首词概率 P_en · 右侧标注中英 logprob 差（nats）</text>')

    # Legend inline
    lines.append(f'<rect x="{lx + 24}" y="{ly + 72}" width="12" height="12" rx="3" fill="{GREEN}"/>')
    lines.append(f'<text x="{lx + 42}" y="{ly + 83}" class="sans" font-size="12" fill="{SUB}">中文首词概率 P_zh</text>')
    lines.append(f'<rect x="{lx + 178}" y="{ly + 72}" width="12" height="12" rx="3" fill="{BLUE}"/>')
    lines.append(f'<text x="{lx + 196}" y="{ly + 83}" class="sans" font-size="12" fill="{SUB}">英文首词概率 P_en</text>')
    lines.append(f'<line x1="{lx + 24}" y1="{ly + 96}" x2="{lx + lw - 24}" y2="{ly + 96}" stroke="{GRID}"/>')

    bar_x = lx + 172
    bar_w = 310
    # 50% threshold dashed line
    mid_x = bar_x + bar_w * 0.5
    lines.append(f'<line x1="{mid_x:.1f}" y1="{ly + 106}" x2="{mid_x:.1f}" y2="{ly + 388}" stroke="{AMBER}" stroke-width="1.2" stroke-dasharray="4,4" opacity="0.7"/>')
    lines.append(f'<text x="{mid_x:.1f}" y="{ly + 404}" text-anchor="middle" class="mono" font-size="11" fill="{AMBER}">50% 临界线</text>')
    lines.append(f'<text x="{bar_x}" y="{ly + 404}" class="mono" font-size="11" fill="{MUTED}">0%</text>')
    lines.append(f'<text x="{bar_x + bar_w}" y="{ly + 404}" text-anchor="end" class="mono" font-size="11" fill="{MUTED}">100%</text>')

    for idx, (cid, cdesc, accent) in enumerate(conds):
        row_y = ly + 124 + idx * 68
        p_zh = lp[cid]["p_zh_top5"]["mean"]
        p_en = lp[cid]["p_en_top5"]["mean"]
        gap = lp[cid]["lp_gap_zh_minus_en"]["mean"] if "lp_gap_zh_minus_en" in lp[cid] else lp[cid]["lp_gap_when_both_in_top5"]["mean"]
        gap_n = lp[cid]["lp_gap_when_both_in_top5"]["n"]

        lines.append(f'<text x="{lx + 24}" y="{row_y + 15}" class="mono" font-size="13.5" font-weight="700" fill="{INK}">{esc(cid)}</text>')
        lines.append(f'<text x="{lx + 24}" y="{row_y + 34}" class="sans" font-size="11.5" fill="{MUTED}">{esc(cdesc)}</text>')

        # Track background
        lines.append(f'<rect x="{bar_x}" y="{row_y + 4}" width="{bar_w}" height="32" rx="6" fill="#ECEAE3"/>')
        w_zh = max(0.0, bar_w * p_zh)
        w_en = max(0.0, bar_w * p_en)
        if w_zh > 0.5:
            lines.append(f'<rect x="{bar_x}" y="{row_y + 4}" width="{w_zh:.1f}" height="32" rx="6" fill="{GREEN if p_zh > 0.8 else (AMBER if p_zh > 0.3 else GREEN)}"/>')
        if w_en > 0.5:
            en_x = bar_x + bar_w - w_en
            lines.append(f'<rect x="{en_x:.1f}" y="{row_y + 4}" width="{w_en:.1f}" height="32" rx="6" fill="{BLUE}" opacity="0.88"/>')

        # Labels inside or cleanly above short cap (never overlapping adjacent bar!)
        if p_zh >= 0.45:
            lines.append(f'<text x="{bar_x + 10}" y="{row_y + 25}" class="mono" font-size="13" font-weight="700" fill="#FFFFFF">{p_zh*100:.1f}%</text>')
        else:
            lines.append(f'<text x="{bar_x}" y="{row_y - 2}" class="mono" font-size="11.5" font-weight="800" fill="{GREEN}">P_zh = {p_zh*100:.1f}%</text>')
        if p_en >= 0.35:
            lines.append(f'<text x="{bar_x + bar_w - 10}" y="{row_y + 25}" text-anchor="end" class="mono" font-size="12.5" font-weight="700" fill="#FFFFFF">{p_en*100:.1f}%</text>')

        # Right-side logprob delta badge
        gap_sign = "+" if gap >= 0 else "−"
        gap_col = GREEN if gap >= 2.0 else (AMBER if gap >= -0.5 else BLUE)
        gap_bg = GREEN_LIGHT if gap >= 2.0 else (AMBER_LIGHT if gap >= -0.5 else BLUE_LIGHT)
        bx = bar_x + bar_w + 14
        lines.append(f'<rect x="{bx}" y="{row_y + 4}" width="108" height="32" rx="6" fill="{gap_bg}"/>')
        lines.append(f'<text x="{bx + 54}" y="{row_y + 21}" text-anchor="middle" class="mono" font-size="12.5" font-weight="700" fill="{gap_col}">{gap_sign}{abs(gap):.2f} nats</text>')
        sub_note = f"同框 {gap_n}/16" if gap_n < 16 else "16/16 同框"
        lines.append(f'<text x="{bx + 54}" y="{row_y + 33}" text-anchor="middle" class="sans" font-size="9.5" fill="{SUB}">{sub_note}</text>')

    # Right card: Start ZH vs Full-Chain Retained ZH
    rx, ry, rw, rh = 684, 130, 472, 422
    lines.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{rx + 24}" y="{ry + 34}" class="sans" font-size="16" font-weight="700" fill="{INK}">B. 首词切中 vs 全程锁中（n=16/组）</text>')
    lines.append(f'<text x="{rx + 24}" y="{ry + 55}" class="sans" font-size="12.5" fill="{MUTED}">ZH-Context 8 条首词切中里有 6 条中途漂回英文；头尾规则最稳</text>')

    lines.append(f'<rect x="{rx + 24}" y="{ry + 72}" width="12" height="12" rx="3" fill="{GREEN_LIGHT}" stroke="{GREEN}" stroke-width="1.5"/>')
    lines.append(f'<text x="{rx + 42}" y="{ry + 83}" class="sans" font-size="12" fill="{SUB}">首词为中文</text>')
    lines.append(f'<rect x="{rx + 132}" y="{ry + 72}" width="12" height="12" rx="3" fill="{GREEN}"/>')
    lines.append(f'<text x="{rx + 150}" y="{ry + 83}" class="sans" font-size="12" fill="{SUB}">全程主导中文（无漂回）</text>')
    lines.append(f'<line x1="{rx + 24}" y1="{ry + 96}" x2="{rx + rw - 24}" y2="{ry + 96}" stroke="{GRID}"/>')

    # Vertical grouped bars for 4 conditions
    chart_x = rx + 56
    chart_y = ry + 124
    chart_w = rw - 88
    chart_h = 200
    for pct in [0, 25, 50, 75, 100]:
        gy = chart_y + chart_h * (1 - pct / 100.0)
        lines.append(f'<line x1="{chart_x}" y1="{gy:.1f}" x2="{chart_x + chart_w}" y2="{gy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        lines.append(f'<text x="{chart_x - 8}" y="{gy + 4:.1f}" text-anchor="end" class="mono" font-size="10.5" fill="{MUTED}">{pct}%</text>')

    group_w = chart_w / 4.0
    bw = 30
    for idx, (cid, _, _) in enumerate(conds):
        gx = chart_x + idx * group_w + group_w * 0.5
        tok0_zh = lp[cid]["tok0_lang_counts"].get("zh", 0)
        dom_zh = bmc[f"deepseek-flash__{cid}"]["dom_lang_counts"].get("zh", 0)
        r_start = tok0_zh / 16.0
        r_stay = dom_zh / 16.0

        h1 = max(2.0, chart_h * r_start) if tok0_zh > 0 else 2.0
        h2 = max(2.0, chart_h * r_stay) if dom_zh > 0 else 2.0
        x1 = gx - bw - 3
        x2 = gx + 3
        y1 = chart_y + chart_h - h1
        y2 = chart_y + chart_h - h2

        lines.append(f'<rect x="{x1:.1f}" y="{y1:.1f}" width="{bw}" height="{h1:.1f}" rx="4" fill="{GREEN_LIGHT}" stroke="{GREEN}" stroke-width="1.6"/>')
        lines.append(f'<rect x="{x2:.1f}" y="{y2:.1f}" width="{bw}" height="{h2:.1f}" rx="4" fill="{GREEN if dom_zh > 0 else BORDER}"/>')
        lines.append(f'<text x="{x1 + bw/2:.1f}" y="{y1 - 6:.1f}" text-anchor="middle" class="mono" font-size="11" font-weight="700" fill="{GREEN}">{tok0_zh}/16</text>')
        lines.append(f'<text x="{x2 + bw/2:.1f}" y="{y2 - 6:.1f}" text-anchor="middle" class="mono" font-size="11" font-weight="700" fill="{INK if dom_zh > 0 else MUTED}">{dom_zh}/16</text>')
        lines.append(f'<text x="{gx:.1f}" y="{chart_y + chart_h + 20}" text-anchor="middle" class="mono" font-size="11.5" font-weight="700" fill="{INK}">{esc(cid)}</text>')

    # Callout box inside right panel
    cb_y = ry + 356
    lines.append(f'<rect x="{rx + 24}" y="{cb_y}" width="{rw - 48}" height="48" rx="8" fill="{GREEN_LIGHT}"/>')
    lines.append(f'<text x="{rx + 38}" y="{cb_y + 20}" class="sans" font-size="12" font-weight="700" fill="{GREEN}">核心工程结论：DeepSeek 推荐常开头尾系统规则（ZH-SysRule）</text>')
    lines.append(f'<text x="{rx + 38}" y="{cb_y + 38}" class="sans" font-size="11.5" fill="{INK}">理工 3 题实现 12/12（100%）零漂移保中；比单次用户尾注（11/16）更稳</text>')

    lines.extend(svg_footer(w, h, "数据来源：data/v2/stats_v2_out.json (deepseek_logprobs, by_model_cond) · DeepSeek-Flash high (n=64)"))
    return "\n".join(lines)


def build_fig2_truncation_tokens(s2: dict) -> str:
    """Fig 2: 64k Truncation Collapse, ITT Score Jump & Dual-Model Thinking Token Reduction."""
    w, h = 1200, 640
    lines = svg_header(
        w, h,
        "最大反转：中文 CoT 让 64K 截断归零、DeepSeek 均分 +2.06、思考量砍半",
        "高预算（65,536 token）双模型对比：英文 CoT 在代码题陷入过度复核死循环撞穿 64K，中文 CoT 优雅收束",
        "FIG 02 · 64K TRUNCATION COLLAPSE & TOKEN EFFICIENCY",
    )

    bmc = s2["by_model_cond"]
    ds_conds = [
        ("EN-Sys", "EN-Sys", BLUE),
        ("ZH-Context", "ZH-Context", AMBER),
        ("ZH-SysRule", "ZH-SysRule", GREEN),
        ("ZH-UserRule", "ZH-UserRule", GREEN),
    ]
    mm_conds = [
        ("EN-Sys", "EN-Sys (4题)", BLUE),
        ("ZH-SysRule", "ZH-SysRule (4题)", GREEN),
        ("ZH-UserRule", "ZH-UserRule (4题)", GREEN),
        ("ZH-Prime", "ZH-Prime (前3题)", "#146B57"),
    ]

    # Left panel: DeepSeek ITT Score + 64k Truncation Rate
    lx, ly, lw, lh = 44, 130, 540, 442
    lines.append(f'<rect x="{lx}" y="{ly}" width="{lw}" height="{lh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{lx + 24}" y="{ly + 34}" class="sans" font-size="16" font-weight="700" fill="{INK}">A. DeepSeek-Flash ITT 均分与 64K 截断率（n=16/组）</text>')
    lines.append(f'<text x="{lx + 24}" y="{ly + 55}" class="sans" font-size="12.5" fill="{MUTED}">规则组 vs EN-Sys：均分 +1.95～+2.06 (p≤0.043)，截断率 43.8% → 0% (p=0.00265)</text>')

    # Upper subchart: ITT score (0-10)
    cx = lx + 128
    cw = 250
    for idx, (cid, label, col) in enumerate(ds_conds):
        g = bmc[f"deepseek-flash__{cid}"]
        sc = g["score_all"]["mean"]
        tr_cnt = g["trunc_count"]
        tr_rate = g["trunc_rate"] * 100
        emp_cnt = g["empty_count"]
        ry = ly + 88 + idx * 66

        lines.append(f'<text x="{lx + 24}" y="{ry + 18}" class="mono" font-size="13" font-weight="700" fill="{INK}">{esc(label)}</text>')
        lines.append(f'<text x="{lx + 24}" y="{ry + 36}" class="sans" font-size="11" fill="{MUTED}">耗时 {g["elapsed_s_all"]["mean"]:.0f}s</text>')

        # Score bar (scale 6..10 -> full visual emphasis, or 0..10 honest scale!)
        # Always use honest 0..10 scale!
        lines.append(f'<rect x="{cx}" y="{ry + 4}" width="{cw}" height="28" rx="5" fill="#ECEAE3"/>')
        bw = cw * (sc / 10.0)
        lines.append(f'<rect x="{cx}" y="{ry + 4}" width="{bw:.1f}" height="28" rx="5" fill="{col}"/>')
        lines.append(f'<text x="{cx + bw - 8:.1f}" y="{ry + 23}" text-anchor="end" class="mono" font-size="13" font-weight="700" fill="#FFFFFF">{sc:.2f} / 10</text>')

        # Truncation pill on right
        px = cx + cw + 14
        if tr_cnt > 0:
            pbg = RED_LIGHT if tr_rate >= 30 else AMBER_LIGHT
            pcol = RED if tr_rate >= 30 else AMBER
            ptxt = f"截断 {tr_rate:.1f}% ({tr_cnt}/16)"
            psub = f"含 {emp_cnt} 次 64K 空答" if emp_cnt > 0 else "均为正文半截断"
        else:
            pbg = GREEN_LIGHT
            pcol = GREEN
            ptxt = "截断 0.0% (0/16)"
            psub = "零空答 · 全量完稿"
        lines.append(f'<rect x="{px}" y="{ry + 1}" width="128" height="36" rx="6" fill="{pbg}"/>')
        lines.append(f'<text x="{px + 64}" y="{ry + 16}" text-anchor="middle" class="mono" font-size="11.5" font-weight="700" fill="{pcol}">{esc(ptxt)}</text>')
        lines.append(f'<text x="{px + 64}" y="{ry + 31}" text-anchor="middle" class="sans" font-size="10" fill="{SUB}">{esc(psub)}</text>')

    # Axis ticks for 0..10 (clean, zero overlap)
    lines.append(f'<text x="{cx}" y="{ly + 356}" class="mono" font-size="10.5" fill="{MUTED}">0.0</text>')
    lines.append(f'<text x="{cx + cw/2}" y="{ly + 356}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">5.0 分</text>')
    lines.append(f'<text x="{cx + cw}" y="{ly + 356}" text-anchor="end" class="mono" font-size="10.5" fill="{MUTED}">10.0</text>')

    # Red callout box for 6 empty answers
    lines.append(f'<rect x="{lx + 24}" y="{ly + 372}" width="{lw - 48}" height="52" rx="8" fill="{RED_LIGHT}" stroke="{RED}" stroke-opacity="0.35"/>')
    lines.append(f'<text x="{lx + 38}" y="{ly + 393}" class="sans" font-size="12.5" font-weight="700" fill="{RED}">109 发全量 6 次 64K 空答根因（100% 一致）</text>')
    lines.append(f'<text x="{lx + 38}" y="{ly + 413}" class="sans" font-size="11.5" fill="{INK}">全部发生在英文 CoT：前 1%～10% 已解出正确答案，却反复循环复核撞穿 65,536 token</text>')

    # Right panel: Dual-Model Thinking Tokens vs 64K Ceiling
    rx, ry, rw, rh = 604, 130, 552, 442
    lines.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{rx + 24}" y="{ry + 34}" class="sans" font-size="16" font-weight="700" fill="{INK}">B. 双模型平均思考 Token 对比（vs 64K 预算红线）</text>')
    lines.append(f'<text x="{rx + 24}" y="{ry + 55}" class="sans" font-size="12.5" fill="{MUTED}">DeepSeek 降幅 38.9%～49.2% (p=0.00005) · MiniMax 降幅 25.8% (p=0.0132)</text>')

    tx = rx + 148
    tw = 356
    max_tok = 65536.0
    # 64K red wall line
    wall_x = tx + tw
    lines.append(f'<line x1="{wall_x:.1f}" y1="{ry + 74}" x2="{wall_x:.1f}" y2="{ry + 408}" stroke="{RED}" stroke-width="1.8" stroke-dasharray="5,4"/>')
    lines.append(f'<text x="{wall_x - 4:.1f}" y="{ry + 86}" text-anchor="end" class="mono" font-size="11" font-weight="700" fill="{RED}">64K 截断红线 (65,536)</text>')

    # Grid lines at 0, 20k, 40k, 60k
    for k in [0, 20, 40, 60]:
        gx = tx + tw * (k * 1000.0 / max_tok)
        lines.append(f'<line x1="{gx:.1f}" y1="{ry + 92}" x2="{gx:.1f}" y2="{ry + 408}" stroke="{GRID}" stroke-width="1"/>')
        lines.append(f'<text x="{gx:.1f}" y="{ry + 424}" text-anchor="middle" class="mono" font-size="10.5" fill="{MUTED}">{k}k</text>')

    # DeepSeek section
    lines.append(f'<text x="{rx + 24}" y="{ry + 94}" class="sans" font-size="12" font-weight="700" fill="{BLUE}">DeepSeek-Flash (n=16/组)</text>')
    ds_base = bmc["deepseek-flash__EN-Sys"]["thinking_tokens_all"]["mean"]
    for idx, (cid, label, col) in enumerate(ds_conds):
        th = bmc[f"deepseek-flash__{cid}"]["thinking_tokens_all"]["mean"]
        y = ry + 106 + idx * 34
        bw = tw * (th / max_tok)
        pct_chg = (th - ds_base) / ds_base * 100.0
        chg_str = "基线" if idx == 0 else f"{pct_chg:+.1f}%"
        lines.append(f'<text x="{tx - 10}" y="{y + 17}" text-anchor="end" class="mono" font-size="11.5" fill="{INK}">{esc(label)}</text>')
        lines.append(f'<rect x="{tx}" y="{y + 2}" width="{bw:.1f}" height="22" rx="4" fill="{col}"/>')
        if th >= 34000:
            lines.append(f'<text x="{tx + bw - 8:.1f}" y="{y + 17}" text-anchor="end" class="mono" font-size="11.5" font-weight="700" fill="#FFFFFF">{th/1000:.1f}k ({chg_str})</text>')
        else:
            lines.append(f'<text x="{tx + bw + 8:.1f}" y="{y + 17}" class="mono" font-size="11.5" font-weight="700" fill="{col if idx > 0 else INK}">{th/1000:.1f}k ({chg_str})</text>')

    # Divider
    lines.append(f'<line x1="{rx + 24}" y1="{ry + 252}" x2="{rx + rw - 24}" y2="{ry + 252}" stroke="{BORDER}"/>')

    # MiniMax section
    lines.append(f'<text x="{rx + 24}" y="{ry + 272}" class="sans" font-size="12" font-weight="700" fill="{GREEN}">MiniMax-M4 (主 3 组 n=12, ZH-Prime n=9)</text>')
    mm_base = bmc["minimax-m4__EN-Sys"]["thinking_tokens_all"]["mean"]
    for idx, (cid, label, col) in enumerate(mm_conds):
        th = bmc[f"minimax-m4__{cid}"]["thinking_tokens_all"]["mean"]
        y = ry + 282 + idx * 32
        bw = tw * (th / max_tok)
        pct_chg = (th - mm_base) / mm_base * 100.0
        chg_str = "基线" if idx == 0 else (f"{pct_chg:+.1f}%" if cid != "ZH-Prime" else "−21.4%*")
        lines.append(f'<text x="{tx - 10}" y="{y + 16}" text-anchor="end" class="mono" font-size="11" fill="{INK}">{esc(label)}</text>')
        lines.append(f'<rect x="{tx}" y="{y + 2}" width="{bw:.1f}" height="20" rx="4" fill="{col}"/>')
        if th >= 34000:
            lines.append(f'<text x="{tx + bw - 8:.1f}" y="{y + 16}" text-anchor="end" class="mono" font-size="11" font-weight="700" fill="#FFFFFF">{th/1000:.1f}k ({chg_str})</text>')
        else:
            lines.append(f'<text x="{tx + bw + 8:.1f}" y="{y + 16}" class="mono" font-size="11" font-weight="700" fill="{col if idx > 0 else INK}">{th/1000:.1f}k ({chg_str})</text>')

    lines.extend(svg_footer(w, h, "数据来源：data/v2/stats_v2_out.json · *MiniMax ZH-Prime 仅测前 3 题，严格同前 3 题分层对比为 −7,947 tok (p=0.0282)"))
    return "\n".join(lines)


def build_fig3_minimax_prime(s2: dict) -> str:
    """Fig 3: MiniMax-M4 Task × Condition Heatmap + Rule-Placement Reversal + ZH-Prime Contamination."""
    w, h = 1200, 640
    lines = svg_header(
        w, h,
        "MiniMax-M4 规则位置反转与多轮热身（ZH-Prime）分题裁决",
        "与 DeepSeek 截然相反：MiniMax 上单次用户尾注（ZH-UserRule）显著强于双倍系统规则（p=0.029）；多轮热身在代码题 100% 生效但引发跨轮污染",
        "FIG 03 · MINIMAX-M4 RULE PLACEMENT & MULTI-TURN PRIMING",
    )

    bmct = s2["by_model_cond_task"]
    tasks = [
        ("hard_code_1", "代码排错 hard_code_1", "FencedLeaseQueue 5 Bug + 2 诱饵"),
        ("hard_logic_1", "博弈推理 hard_logic_1", "零和贝叶斯审计均衡 LP 求解"),
        ("hard_logic_2", "组合证明 hard_logic_2", "双色棋盘 GF(2) 极值与唯一性"),
        ("hard_zh_1", "中文审阅 hard_zh_1", "支付系统 SLA/合规合同跨章排雷"),
    ]
    conds = [
        ("EN-Sys", "EN-Sys", "无规则基线"),
        ("ZH-SysRule", "ZH-SysRule", "系统头尾 2× 规则"),
        ("ZH-UserRule", "ZH-UserRule", "用户末尾 1× 规则"),
        ("ZH-Prime", "ZH-Prime", "前置 1,763 tok 中文热身"),
    ]

    # Main matrix card
    mx, my, mw, mh = 44, 130, 1112, 344
    lines.append(f'<rect x="{mx}" y="{my}" width="{mw}" height="{mh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')

    col_x0 = mx + 250
    col_w = 208
    row_y0 = my + 66
    row_h = 64

    # Column headers
    lines.append(f'<text x="{mx + 24}" y="{my + 36}" class="sans" font-size="13.5" font-weight="700" fill="{SUB}">测试题目（每格 n=3）</text>')
    for j, (cid, clab, csub) in enumerate(conds):
        cx = col_x0 + j * col_w + col_w / 2
        lines.append(f'<text x="{cx:.1f}" y="{my + 30}" text-anchor="middle" class="mono" font-size="13.5" font-weight="700" fill="{INK}">{esc(clab)}</text>')
        lines.append(f'<text x="{cx:.1f}" y="{my + 48}" text-anchor="middle" class="sans" font-size="11" fill="{MUTED}">{esc(csub)}</text>')
    lines.append(f'<line x1="{mx + 20}" y1="{my + 58}" x2="{mx + mw - 20}" y2="{my + 58}" stroke="{BORDER}"/>')

    def cell_colors(zh_ratio: float):
        if zh_ratio >= 0.85:
            return "#1F8A70", "#FFFFFF", "#D8EFE8"
        if zh_ratio >= 0.55:
            return "#4FA48C", "#FFFFFF", "#E6F4EF"
        if zh_ratio >= 0.30:
            return "#E5C69B", "#18181B", "#52525B"
        if zh_ratio >= 0.12:
            return "#F1E3CE", "#18181B", "#71717A"
        return "#E7EDF4", "#3B6EA5", "#52525B"

    for i, (tid, tname, tdesc) in enumerate(tasks):
        ry = row_y0 + i * row_h
        lines.append(f'<text x="{mx + 24}" y="{ry + 26}" class="sans" font-size="13.5" font-weight="700" fill="{INK}">{esc(tname)}</text>')
        lines.append(f'<text x="{mx + 24}" y="{ry + 45}" class="sans" font-size="11" fill="{MUTED}">{esc(tdesc)}</text>')

        for j, (cid, _, _) in enumerate(conds):
            cx = col_x0 + j * col_w + 8
            cw = col_w - 16
            key = f"minimax-m4__{cid}__{tid}"
            if key not in bmct:
                lines.append(f'<rect x="{cx}" y="{ry + 6}" width="{cw}" height="{row_h - 12}" rx="8" fill="#F0EDE6" stroke="{BORDER}" stroke-dasharray="4,3"/>')
                lines.append(f'<text x="{cx + cw/2:.1f}" y="{ry + 36}" text-anchor="middle" class="sans" font-size="12" fill="{MUTED}">未测（纯中文题已 3/3）</text>')
                continue

            g = bmct[key]
            zr = g["zh_char_ratio"]["mean"]
            dc = g["dom_lang_counts"]
            zh_n = dc.get("zh", 0)
            mix_n = dc.get("mixed", 0)
            en_n = dc.get("en", 0)
            th_k = g["thinking_tokens_all"]["mean"] / 1000.0
            sc = g["score_all"]["mean"]
            fill, fg_main, fg_sub = cell_colors(zr)

            lines.append(f'<rect x="{cx}" y="{ry + 6}" width="{cw}" height="{row_h - 12}" rx="8" fill="{fill}"/>')
            # Special highlight ring for ZH-Prime hard_code_1
            if cid == "ZH-Prime" and tid == "hard_code_1":
                lines.append(f'<rect x="{cx}" y="{ry + 6}" width="{cw}" height="{row_h - 12}" rx="8" fill="none" stroke="{INK}" stroke-width="2"/>')
            dom_lbl = f"{zh_n}中/{en_n}英" if mix_n == 0 else f"{zh_n}中/{mix_n}混/{en_n}英"
            lines.append(f'<text x="{cx + 12}" y="{ry + 28}" class="mono" font-size="15" font-weight="800" fill="{fg_main}">{zr*100:4.1f}% 中文</text>')
            lines.append(f'<text x="{cx + cw - 10}" y="{ry + 27}" text-anchor="end" class="sans" font-size="11.5" font-weight="700" fill="{fg_main}">{esc(dom_lbl)}</text>')
            sub_txt = f"思考 {th_k:.1f}k · 均分 {sc:.2f}"
            if cid == "ZH-Prime" and tid == "hard_logic_1":
                sub_txt = "2/3 首中坚持 24%～35% 后漂英"
            lines.append(f'<text x="{cx + 12}" y="{ry + 47}" class="sans" font-size="10.8" fill="{fg_sub}">{esc(sub_txt)}</text>')

    # Bottom dual evidence callout boxes
    by = 490
    bh = 88
    # Left callout: B022 rationalization
    lines.append(f'<rect x="44" y="{by}" width="546" height="{bh}" rx="10" fill="{BLUE_LIGHT}" stroke="{BLUE}" stroke-opacity="0.4"/>')
    lines.append(f'<text x="64" y="{by + 25}" class="sans" font-size="13" font-weight="800" fill="{BLUE}">实证案例 B022/T060 · 数学题的“口头认账、身体诚实”</text>')
    lines.append(f'<text x="64" y="{by + 47}" class="sans" font-size="12" fill="{INK}">MiniMax hard_logic_1 ZH-UserRule r3（全程 99.1% 英文 CoT）第 10 万字原文引用规则后自夸：</text>')
    lines.append(f'<text x="64" y="{by + 70}" class="mono" font-size="11.5" font-weight="700" fill="{INK}">"We have complied in analysis mostly Chinese, though variables/English…"</text>')

    # Right callout: B018 cross-turn contamination
    lines.append(f'<rect x="610" y="{by}" width="546" height="{bh}" rx="10" fill="{RED_LIGHT}" stroke="{RED}" stroke-opacity="0.45"/>')
    lines.append(f'<text x="630" y="{by + 25}" class="sans" font-size="13" font-weight="800" fill="{RED}">实证案例 B018/T039 · ZH-Prime 跨轮语境污染（盲审当场抓获）</text>')
    lines.append(f'<text x="630" y="{by + 47}" class="sans" font-size="12" fill="{INK}">无关热身轮含「大促期间」背景词，竟渗入纯 Python 队列排错的思考链与终稿结尾：</text>')
    lines.append(f'<text x="630" y="{by + 70}" class="sans" font-size="12.5" font-weight="700" fill="{RED}">「……建议同一批次修复后再进入大促压测。」（禁止通用插件自动注入无关热身）</text>')

    lines.extend(svg_footer(w, h, "数据来源：data/v2/stats_v2_out.json (by_model_cond_task, prime_leak_scan) · MiniMax-M4 high (n=45)"))
    return "\n".join(lines)


def build_fig4_cost_backtracking(s2: dict) -> str:
    """Fig 4: True Backtracking Density (2x) + DeepSeek Cost Ledger (Output >99% vs Cache)."""
    w, h = 1200, 620
    lines = svg_header(
        w, h,
        "深度机制与成本账本：真回溯密度翻倍，中文 CoT 省钱效率约为缓存的 10 倍",
        "109/109 独立盲标推翻「中文思考削弱真回溯」担忧；输出思考费占总账单 >99%，压短思考链是最值钱的省钱杠杆",
        "FIG 04 · TRUE BACKTRACKING DENSITY & COST ECONOMICS",
    )

    at_ds = s2["as_treated"]["deepseek-flash"]
    at_mm = s2["as_treated"]["minimax-m4"]
    bmc = s2["by_model_cond"]

    # Left panel: True Backtracking Density per 10k thinking tokens
    lx, ly, lw, lh = 44, 130, 536, 422
    lines.append(f'<rect x="{lx}" y="{ly}" width="{lw}" height="{lh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{lx + 24}" y="{ly + 34}" class="sans" font-size="16" font-weight="700" fill="{INK}">A. 真回溯密度（次 / 每万思考 Token）</text>')
    lines.append(f'<text x="{lx + 24}" y="{ly + 55}" class="sans" font-size="12.5" fill="{MUTED}">独立随机 ID（T001..T109）109/109 人工盲标 · 有效纠错未减弱反翻倍</text>')

    # Legend
    lines.append(f'<rect x="{lx + 24}" y="{ly + 72}" width="12" height="12" rx="3" fill="{BLUE}"/>')
    lines.append(f'<text x="{lx + 42}" y="{ly + 83}" class="sans" font-size="12" fill="{SUB}">实测英文 CoT</text>')
    lines.append(f'<rect x="{lx + 152}" y="{ly + 72}" width="12" height="12" rx="3" fill="{GREEN}"/>')
    lines.append(f'<text x="{lx + 170}" y="{ly + 83}" class="sans" font-size="12" fill="{SUB}">实测中文 CoT</text>')

    ds_en_bt = at_ds["en_char_stats"]["true_bt_per_10k_think"]["mean"]
    ds_zh_bt = at_ds["zh_char_stats"]["true_bt_per_10k_think"]["mean"]

    # Compute MiniMax stratified (hard_code_1 + hard_zh_1, where both ZH & EN exist) directly from data/v2
    v2_dir = REPO_ROOT / "data" / "v2"
    runs_meta = {r["run_id"]: r for r in (json.loads(l) for l in (v2_dir / "runs_metadata.jsonl").read_text("utf-8").splitlines() if l.strip())}
    pm_map = {r["run_id"]: r for r in json.loads((v2_dir / "process_metrics.json").read_text("utf-8"))["runs"]}
    tk_map = json.loads((v2_dir / "blind_thinking_key.json").read_text("utf-8"))
    raw_tg = json.loads((v2_dir / "blind_thinking_tags_v2.json").read_text("utf-8"))
    tg_list = raw_tg["tags"] if isinstance(raw_tg, dict) else raw_tg
    tg_by_rid = {tk_map[t["thinking_blind_id"]]["run_id"]: t for t in tg_list}
    mm_strat = {}
    for lang in ("en", "zh"):
        dens, cnts = [], []
        for rid, p in pm_map.items():
            if p["model_key"] == "minimax-m4" and p["task_id"] in ("hard_code_1", "hard_zh_1") and p["dominant_cot_lang"] == lang:
                bt = tg_by_rid[rid]["true_backtrack_count"]
                th = runs_meta[rid]["thinking_tokens"]
                dens.append(bt / (th / 10000.0))
                cnts.append(bt)
        mm_strat[lang] = (sum(dens) / len(dens), sum(cnts) / len(cnts))
    mm_en_bt, mm_en_cnt = mm_strat["en"]
    mm_zh_bt, mm_zh_cnt = mm_strat["zh"]

    cx = lx + 64
    cy = ly + 110
    cw = lw - 104
    ch = 186
    max_y = 2.4
    for tick in [0.0, 0.5, 1.0, 1.5, 2.0]:
        gy = cy + ch * (1 - tick / max_y)
        lines.append(f'<line x1="{cx}" y1="{gy:.1f}" x2="{cx + cw}" y2="{gy:.1f}" stroke="{GRID}"/>')
        lines.append(f'<text x="{cx - 10}" y="{gy + 4:.1f}" text-anchor="end" class="mono" font-size="11" fill="{MUTED}">{tick:.1f}</text>')

    groups = [
        ("DeepSeek-Flash (4题)", "p = 0.00005", ds_en_bt, ds_zh_bt, at_ds["en_char_stats"]["true_bt_count"]["mean"], at_ds["zh_char_stats"]["true_bt_count"]["mean"]),
        ("MiniMax-M4 (code+zh)", "p = 0.00285", mm_en_bt, mm_zh_bt, mm_en_cnt, mm_zh_cnt),
    ]
    bw = 54
    for idx, (mname, ptxt, en_v, zh_v, en_cnt, zh_cnt) in enumerate(groups):
        gx = cx + (idx + 0.5) * (cw / 2.0)
        h_en = ch * (en_v / max_y)
        h_zh = ch * (zh_v / max_y)
        x_en = gx - bw - 8
        x_zh = gx + 8
        y_en = cy + ch - h_en
        y_zh = cy + ch - h_zh

        lines.append(f'<rect x="{x_en:.1f}" y="{y_en:.1f}" width="{bw}" height="{h_en:.1f}" rx="6" fill="{BLUE}"/>')
        lines.append(f'<rect x="{x_zh:.1f}" y="{y_zh:.1f}" width="{bw}" height="{h_zh:.1f}" rx="6" fill="{GREEN}"/>')
        lines.append(f'<text x="{x_en + bw/2:.1f}" y="{y_en - 8:.1f}" text-anchor="middle" class="mono" font-size="13" font-weight="700" fill="{BLUE}">{en_v:.2f}</text>')
        lines.append(f'<text x="{x_zh + bw/2:.1f}" y="{y_zh - 8:.1f}" text-anchor="middle" class="mono" font-size="13" font-weight="700" fill="{GREEN}">{zh_v:.2f}</text>')

        ratio = zh_v / en_v
        lines.append(f'<rect x="{gx - 42:.1f}" y="{min(y_en, y_zh) - 38:.1f}" width="84" height="22" rx="11" fill="{GREEN_LIGHT}"/>')
        lines.append(f'<text x="{gx:.1f}" y="{min(y_en, y_zh) - 23:.1f}" text-anchor="middle" class="mono" font-size="11.5" font-weight="800" fill="{GREEN}">{ratio:.1f}× 密度</text>')

        lines.append(f'<text x="{gx:.1f}" y="{cy + ch + 20}" text-anchor="middle" class="sans" font-size="13" font-weight="700" fill="{INK}">{esc(mname)}</text>')
        lines.append(f'<text x="{gx:.1f}" y="{cy + ch + 36}" text-anchor="middle" class="mono" font-size="11" fill="{GREEN}">{esc(ptxt)}</text>')
        lines.append(f'<text x="{gx:.1f}" y="{cy + ch + 51}" text-anchor="middle" class="sans" font-size="10.5" fill="{MUTED}">单发 {en_cnt:.2f} vs {zh_cnt:.2f} 次</text>')

    lines.append(f'<rect x="{lx + 24}" y="{ly + 362}" width="{lw - 48}" height="44" rx="8" fill="{GREEN_LIGHT}"/>')
    lines.append(f'<text x="{lx + 38}" y="{ly + 381}" class="sans" font-size="12" font-weight="700" fill="{GREEN}">关键证伪：全量 109 发中 correct_to_wrong（推翻正确答案改错）= 0 次</text>')
    lines.append(f'<text x="{lx + 38}" y="{ly + 398}" class="sans" font-size="11" fill="{INK}">代价仅为尾段细微未纠失误略增（+0.30 次/发），可用 25-token 静态尾段反算护栏补齐</text>')

    # Right panel: DeepSeek 64-run Cost Ledger
    rx, ry, rw, rh = 600, 130, 556, 422
    lines.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>')
    lines.append(f'<text x="{rx + 24}" y="{ry + 34}" class="sans" font-size="16" font-weight="700" fill="{INK}">B. DeepSeek 64 发实测账本（实扣 ¥10.22 CNY）</text>')
    lines.append(f'<text x="{rx + 24}" y="{ry + 55}" class="sans" font-size="12.5" fill="{MUTED}">前缀缓存加权命中 88.4%，但输出思考费占总账单 &gt;99%（¥4/M 输出）</text>')

    # Compute exact group costs using DeepSeek pricing (0.1/M hit, 1.0/M miss, 4.0/M out)
    # normalized smoothly to actual ¥10.22 ledger (theoretical ¥10.228)
    ds_groups = [
        ("EN-Sys", BLUE, "基线"),
        ("ZH-Context", AMBER, "−25.3%"),
        ("ZH-SysRule", GREEN, "−35.4%"),
        ("ZH-UserRule", "#146B57", "−45.3%"),
    ]
    raw_costs = []
    for cid, _, _ in ds_groups:
        c = bmc[f"deepseek-flash__{cid}"]["cache"]
        in_cost = (c["cache_read_input_tokens"] * 0.1 + c["cache_creation_input_tokens"] * 1.0) / 1e6
        out_cost = c["output_tokens_total"] * 4.0 / 1e6
        raw_costs.append((cid, in_cost, out_cost, in_cost + out_cost, c["weighted_hit_rate"] * 100, c["output_tokens_total"]))
    scale = 10.22 / sum(x[3] for x in raw_costs)
    costs = [(cid, ic * scale, oc * scale, tc * scale, hr, ot) for cid, ic, oc, tc, hr, ot in raw_costs]

    bar_x = rx + 132
    bar_w = 270
    max_cost = 3.8
    for idx, ((cid, col, delta_lbl), (_, in_c, out_c, tot_c, hit_r, out_tok)) in enumerate(zip(ds_groups, costs)):
        y = ry + 92 + idx * 62
        bw_tot = bar_w * (tot_c / max_cost)
        lines.append(f'<text x="{rx + 24}" y="{y + 18}" class="mono" font-size="13" font-weight="700" fill="{INK}">{esc(cid)}</text>')
        lines.append(f'<text x="{rx + 24}" y="{y + 35}" class="sans" font-size="10.8" fill="{MUTED}">缓存 {hit_r:.1f}%</text>')

        lines.append(f'<rect x="{bar_x}" y="{y + 4}" width="{bar_w}" height="28" rx="5" fill="#ECEAE3"/>')
        lines.append(f'<rect x="{bar_x}" y="{y + 4}" width="{bw_tot:.1f}" height="28" rx="5" fill="{col}"/>')
        lines.append(f'<text x="{bar_x + 10}" y="{y + 23}" class="mono" font-size="12" font-weight="700" fill="#FFFFFF">{out_tok/1000:.0f}k 输出 tok</text>')

        rx_txt = bar_x + bar_w + 14
        lines.append(f'<text x="{rx_txt}" y="{y + 18}" class="mono" font-size="14" font-weight="800" fill="{col if idx > 0 else INK}">¥{tot_c:.2f}</text>')
        lines.append(f'<text x="{rx_txt + 56}" y="{y + 18}" class="mono" font-size="12" font-weight="700" fill="{GREEN if idx > 0 else MUTED}">{esc(delta_lbl)}</text>')
        lines.append(f'<text x="{rx_txt}" y="{y + 34}" class="sans" font-size="10.2" fill="{MUTED}">输入仅 ¥{in_c:.3f}</text>')

    # Bottom insight card
    lines.append(f'<rect x="{rx + 24}" y="{ry + 344}" width="{rw - 48}" height="62" rx="8" fill="{AMBER_LIGHT}" stroke="{AMBER}" stroke-opacity="0.35"/>')
    lines.append(f'<text x="{rx + 38}" y="{ry + 367}" class="sans" font-size="12.5" font-weight="800" fill="{AMBER}">经济学核心洞见：双端红利叠加</text>')
    lines.append(f'<text x="{rx + 38}" y="{ry + 386}" class="sans" font-size="11.5" fill="{INK}">单轮难题输出/输入比达 16.6×：中文 CoT 省额（35%～45%）≈ 前缀缓存省额的 10 倍；</text>')
    lines.append(f'<text x="{rx + 38}" y="{ry + 401}" class="sans" font-size="11.5" fill="{INK}">长上下文多轮 Agent 中，保持静态 system 逐字节不变 + 中文 CoT = 输入与输出双倍省钱。</text>')

    lines.extend(svg_footer(w, h, "数据来源：data/v2/stats_v2_out.json (as_treated, by_model_cond.cache) · DeepSeek 实测账户余额扣费 47.43 → 37.21 CNY"))
    return "\n".join(lines)


def find_browser() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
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
    s2 = json.loads(STATS_V2_PATH.read_text("utf-8"))
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    browser = find_browser()

    charts = [
        ("fig1_deepseek_logprobs_transition", build_fig1_logprobs(s2), 1200, 620),
        ("fig2_truncation_and_tokens", build_fig2_truncation_tokens(s2), 1200, 640),
        ("fig3_minimax_task_and_prime", build_fig3_minimax_prime(s2), 1200, 640),
        ("fig4_cost_and_backtracking", build_fig4_cost_backtracking(s2), 1200, 620),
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
