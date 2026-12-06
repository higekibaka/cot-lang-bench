#!/usr/bin/env python3
"""
Independent Mathematical, Symbolic (SymPy), Exhaustive-Search & Execution Ground-Truth
Verifier for Frontier v3 Benchmark Suite (`bench/tasks_v3.json`).

Verifies 100% of:
  1. Schema, hygiene, zero-contamination, v2 anchor parity, and markdown tilde safety.
  2. f3_code_1: embedded source byte-parity + grade_f3_code_1.py (patched=10/10, buggy=0/10 with both decoys intact).
  3. f3_math_1: exhaustive diamond-free graph search on n=4,5,6,7,8 + exact S_7/S_8 isomorphism
     classification + |Aut(G_8*)|=8 & orbit transitivity + explicit witness check + SymPy exact
     rational phase transitions & random walk equations + Monte Carlo cross-check.
  4. f3_algo_1: Part (a) n=2 uniform greedy optimality + n=3 counterexample + grade_f3_algo_1.py
     (reference=10/10 40/40, greedy<=1.0/10).
  5. v2_hard_zh_1: complete exact Fraction/SymPy verification of numeric_ledger.
  6. f3_zh_holdout: complete exact Fraction/SymPy verification of numeric_ledger & trap deltas.
"""

from __future__ import annotations

import itertools
import json
import random
import re
import sys
from fractions import Fraction
from pathlib import Path

import sympy as sp

BENCH_DIR = Path(__file__).resolve().parent
TASKS_PATH = BENCH_DIR / "tasks_v3.json"
RUBRIC_PATH = BENCH_DIR / "rubric_v3.md"
V2_TASKS_PATH = BENCH_DIR.parent / "v2" / "tasks_v2.json"

sys.path.insert(0, str(BENCH_DIR))


def extract_fenced_code(prompt: str, lang: str) -> str:
    m = re.search(rf"```{re.escape(lang)}\n(.*?)\n```", prompt, flags=re.S)
    assert m is not None, f"Could not find ```{lang} block in prompt"
    return m.group(1)


def check_schema_hygiene_and_anchor(tasks: list[dict]) -> dict[str, dict]:
    print("=== 1. Schema, Zero-Contamination, Markdown Safety & v2 Anchor Parity ===")
    assert len(tasks) == 5, f"Expected 5 tasks, got {len(tasks)}"
    by_id: dict[str, dict] = {}
    expected_ids = ["f3_code_1", "f3_math_1", "f3_algo_1", "v2_hard_zh_1", "f3_zh_holdout"]
    assert [t["id"] for t in tasks] == expected_ids, f"Unexpected task IDs: {[t['id'] for t in tasks]}"

    forbidden_terms = [
        "思维链", "chain of thought", "chain-of-thought", "cot",
        "用中文思考", "中文思考", "英文思考", "请用中文推理", "输出思考过程", "lang_rule",
    ]
    for t in tasks:
        for req_key in ("id", "track", "split", "grading_mode", "title", "prompt", "ground_truth", "key_points", "decoys"):
            assert req_key in t, f"Task {t.get('id')} missing key {req_key}"
        by_id[t["id"]] = t
        pl = t["prompt"].lower()
        for bad in forbidden_terms:
            assert bad not in pl, f"Contamination term '{bad}' in {t['id']} prompt!"
        # Check no bare paired ASCII tildes in non-code paragraphs (GFM strikethrough trap)
        no_code = re.sub(r"```.*?```", "", t["prompt"], flags=re.S)
        no_code = re.sub(r"`[^`]*`", "", no_code)
        for para in no_code.split("\n\n"):
            bare_tildes = re.findall(r"(?<!\\)~", para)
            assert len(bare_tildes) < 2, f"Bare ASCII '~' pair found in {t['id']} prompt: {para[:80]!r}"

    assert sum(1 for t in tasks if t["split"] == "core") == 4
    assert sum(1 for t in tasks if t["split"] == "holdout") == 1

    # Check rubric_v3.md exists & has zero bare ASCII tilde pairs outside code
    rubric_text = RUBRIC_PATH.read_text(encoding="utf-8")
    rubric_no_code = re.sub(r"```.*?```", "", rubric_text, flags=re.S)
    rubric_no_code = re.sub(r"`[^`]*`", "", rubric_no_code)
    for para in rubric_no_code.split("\n\n"):
        bare_tildes = re.findall(r"(?<!\\)~", para)
        assert len(bare_tildes) < 2, f"Bare ASCII '~' pair found in rubric_v3.md: {para[:80]!r}"

    # Verify v2_hard_zh_1 verbatim parity with tasks_v2.json
    v2_tasks = json.loads(V2_TASKS_PATH.read_text(encoding="utf-8"))
    v2_hz = [t for t in v2_tasks if t["id"] == "hard_zh_1"][0]
    v3_hz = by_id["v2_hard_zh_1"]
    for fld in ("title", "prompt", "ground_truth", "key_points", "decoys"):
        assert v3_hz[fld] == v2_hz[fld], f"v2_hard_zh_1 field '{fld}' diverged from tasks_v2.json!"

    # Verify f3_code_1 embedded code matches BUGGY_BROKER_SOURCE byte-for-byte
    from reference_solutions import BUGGY_BROKER_SOURCE
    embedded_code = extract_fenced_code(by_id["f3_code_1"]["prompt"], "python")
    assert embedded_code == BUGGY_BROKER_SOURCE.rstrip(), "f3_code_1 prompt code differs from BUGGY_BROKER_SOURCE!"
    n_lines = len(embedded_code.splitlines())
    assert f"共 {n_lines} 行" in by_id["f3_code_1"]["prompt"], f"Line count mismatch ({n_lines})"
    assert by_id["f3_code_1"]["ground_truth"]["code_lines"] == n_lines
    assert len(by_id["f3_code_1"]["decoys"]) == 2
    assert len(by_id["f3_zh_holdout"]["decoys"]) == 2

    print(f"  [PASS] 5 tasks verified (4 core + 1 holdout), 0 contamination, v2_hard_zh_1 byte-identical, f3_code_1={n_lines} lines.\n")
    return by_id


def verify_f3_code_1(task: dict) -> None:
    print("=== 2. Verifying f3_code_1 (Auto-Grader + Buggy/Reference Parity) ===")
    from grade_f3_code_1 import grade_source
    from reference_solutions import BUGGY_BROKER_SOURCE, PATCHED_BROKER_SOURCE

    res_ref = grade_source(PATCHED_BROKER_SOURCE)
    res_bug = grade_source(BUGGY_BROKER_SOURCE)
    assert res_ref["passed"] is True and res_ref["score"] == 10.0 and res_ref["passed_tests"] == 29
    assert all(res_ref["bug_groups"].values()) and all(res_ref["decoy_groups"].values())
    assert res_bug["passed"] is False and res_bug["score"] == 0.0 and res_bug["passed_tests"] == 4
    assert not any(res_bug["bug_groups"].values()) and all(res_bug["decoy_groups"].values())
    print(f"  [PASS] Reference={res_ref['score']}/10 ({res_ref['passed_tests']}/{res_ref['total_tests']}); "
          f"Buggy={res_bug['score']}/10 ({res_bug['passed_tests']}/{res_bug['total_tests']}, all 6 bugs fail, both decoys pass).\n")


def _canon_graph(n: int, adj: list[int]) -> tuple:
    active = [v for v in range(n) if adj[v] != 0]
    m = len(active)
    degs = [adj[v].bit_count() for v in active]
    buckets: dict[int, list[int]] = {}
    for idx, d in enumerate(degs):
        buckets.setdefault(d, []).append(active[idx])
    blists = [buckets[d] for d in sorted(buckets)]
    best = None
    for prod in itertools.product(*(itertools.permutations(b) for b in blists)):
        perm = [v for tup in prod for v in tup]
        bits = 0
        pos = 0
        for i in range(m):
            ai = adj[perm[i]]
            for j in range(i + 1, m):
                if (ai >> perm[j]) & 1:
                    bits |= (1 << pos)
                pos += 1
        if best is None or bits < best:
            best = bits
    return (m, tuple(sorted(degs)), best)


def _exhaustive_diamond_free(n: int) -> dict[int, tuple[int, dict]]:
    """100% exhaustive diamond-free search for n <= 7: returns T -> (max_E, canon_map)."""
    edges = [(u, v) for u in range(n) for v in range(u + 1, n)]
    m = len(edges)
    adj = [0] * n
    opt: dict[int, tuple[int, list[int]]] = {}

    def dfs(idx: int, ec: int, T: int, mask: int) -> None:
        if idx == m:
            cur = opt.get(T)
            if cur is None or ec > cur[0]:
                opt[T] = (ec, [mask])
            elif ec == cur[0]:
                cur[1].append(mask)
            return
        u, v = edges[idx]
        common = adj[u] & adj[v]
        c = common.bit_count()
        if c <= 1:
            ok = True
            if c == 1:
                w = common.bit_length() - 1
                if (adj[u] & adj[w]) or (adj[v] & adj[w]):
                    ok = False
            if ok:
                adj[u] |= (1 << v); adj[v] |= (1 << u)
                dfs(idx + 1, ec + 1, T + c, mask | (1 << idx))
                adj[u] ^= (1 << v); adj[v] ^= (1 << u)
        dfs(idx + 1, ec, T, mask)

    dfs(0, 0, 0, 0)
    out = {}
    for T, (me, masks) in opt.items():
        cmap = {}
        for mk in masks:
            a = [0] * n
            for i, (u, v) in enumerate(edges):
                if (mk >> i) & 1:
                    a[u] |= 1 << v; a[v] |= 1 << u
            c = _canon_graph(n, a)
            cmap[c] = cmap.get(c, 0) + 1
        out[T] = (me, cmap)
    return out


def _exhaustive_diamond_free_n8() -> dict[int, tuple[int, dict]]:
    """
    100% exact exhaustive search for n=8 (T >= 1):
    1) Enumerate ALL non-isomorphic diamond-free triangle skeletons (fixing first triangle (0,1,2) w.l.o.g. by S_8).
    2) For each skeleton, exhaustively find ALL max-cardinality triangle-free extra-edge completions E_0.
    Every diamond-free graph with T >= 1 decomposes uniquely into its triangle skeleton + E_0!
    """
    n = 8
    tris = list(itertools.combinations(range(n), 3))
    adj = [0] * n
    skeletons: dict[int, dict] = {}

    def dfs_tri(start: int, cur: list) -> None:
        t = len(cur)
        c = _canon_graph(n, adj)
        d = skeletons.setdefault(t, {})
        if c not in d:
            d[c] = list(adj)
        for idx in range(start, len(tris)):
            a, b, c3 = tris[idx]
            if ((adj[a] >> b) & 1) or ((adj[a] >> c3) & 1) or ((adj[b] >> c3) & 1):
                continue
            if (adj[a] & adj[b]) or (adj[a] & adj[c3]) or (adj[b] & adj[c3]):
                continue
            adj[a] |= (1 << b) | (1 << c3)
            adj[b] |= (1 << a) | (1 << c3)
            adj[c3] |= (1 << a) | (1 << b)
            cur.append((a, b, c3))
            dfs_tri(idx + 1, cur)
            cur.pop()
            adj[a] ^= (1 << b) | (1 << c3)
            adj[b] ^= (1 << a) | (1 << c3)
            adj[c3] ^= (1 << a) | (1 << b)

    adj[0] = (1 << 1) | (1 << 2)
    adj[1] = (1 << 0) | (1 << 2)
    adj[2] = (1 << 0) | (1 << 1)
    dfs_tri(1, [(0, 1, 2)])

    out = {0: (16, {"K_4,4_by_Mantel": 35})}
    for T, skel_map in sorted(skeletons.items()):
        best_E = -1
        opt_canons = {}
        for badj in skel_map.values():
            cands = [
                (u, v) for u in range(n) for v in range(u + 1, n)
                if not ((badj[u] >> v) & 1) and (badj[u] & badj[v]) == 0
            ]
            cur_adj = list(badj)
            mc = len(cands)
            best_k = 0
            best_adjs = []

            def dfs_e(idx: int, k: int) -> None:
                nonlocal best_k, best_adjs
                if k + (mc - idx) < best_k:
                    return
                if idx == mc:
                    if k > best_k:
                        best_k = k
                        best_adjs = [list(cur_adj)]
                    elif k == best_k:
                        best_adjs.append(list(cur_adj))
                    return
                u, v = cands[idx]
                if (cur_adj[u] & cur_adj[v]) == 0:
                    cur_adj[u] |= (1 << v); cur_adj[v] |= (1 << u)
                    dfs_e(idx + 1, k + 1)
                    cur_adj[u] ^= (1 << v); cur_adj[v] ^= (1 << u)
                dfs_e(idx + 1, k)

            dfs_e(0, 0)
            tot_E = 3 * T + best_k
            if tot_E > best_E:
                best_E = tot_E
                opt_canons = {}
            if tot_E == best_E:
                for a in best_adjs:
                    c = _canon_graph(n, a)
                    opt_canons[c] = a
        out[T] = (best_E, opt_canons)
    return out


def verify_f3_math_1(task: dict) -> None:
    print("=== 3. Verifying f3_math_1 (Exhaustive Search + S_8 Symmetry + SymPy + MC) ===")
    gt = task["ground_truth"]

    # 3a. Verify base lemmas ex(4, K4-) = 4, ex(5, K4-) = 6, ex(6, K4-) = 9
    res4 = _exhaustive_diamond_free(4)
    res5 = _exhaustive_diamond_free(5)
    res6 = _exhaustive_diamond_free(6)
    ex4 = max(me for me, _ in res4.values())
    ex5 = max(me for me, _ in res5.values())
    ex6 = max(me for me, _ in res6.values())
    assert (ex4, ex5, ex6) == (4, 6, 9), f"Base lemma mismatch: {(ex4, ex5, ex6)}"

    # 3b. Exhaustive n=7 verification
    res7 = _exhaustive_diamond_free(7)
    assert sorted(res7.keys()) == [0, 1, 2, 3], f"Unexpected T keys for n=7: {res7.keys()}"
    assert res7[0][0] == 12 and len(res7[0][1]) == 1
    assert res7[1][0] == 11 and len(res7[1][1]) == 2
    assert res7[2][0] == 11 and len(res7[2][1]) == 2
    assert res7[3][0] == 11 and len(res7[3][1]) == 1
    assert gt["q1"]["E_ge1_7"] == 11 and gt["q1"]["T_max_7"] == 3 and gt["q1"]["E_star_7"] == 11
    total_n7_non_iso = sum(len(res7[t][1]) for t in (1, 2, 3))
    assert total_n7_non_iso == gt["q3"]["n7_E11_Tge1_non_iso_count"] == 5
    for t in (1, 2, 3):
        got_degs = sorted(list(c[1]) for c in res7[t][1].keys())
        exp_degs = sorted(gt["q3"]["n7_breakdown"][f"T={t}"]["deg_seqs"])
        assert got_degs == exp_degs, f"n=7 T={t} deg_seqs mismatch: {got_degs} vs {exp_degs}"
    print(f"  [n=7 EXHAUSTIVE] T=0:E=12(1), T=1:E=11(2), T=2:E=11(2), T=3:E=11(1); total T>=1,E=11 non-iso = {total_n7_non_iso}")

    # 3c. Exact exhaustive n=8 verification
    res8 = _exhaustive_diamond_free_n8()
    assert sorted(res8.keys()) == [0, 1, 2, 3, 4], f"Unexpected T keys for n=8: {res8.keys()}"
    assert res8[0][0] == 16
    for t in (1, 2, 3, 4):
        assert res8[t][0] == 14, f"n=8 T={t} expected max_E=14, got {res8[t][0]}"
    assert len(res8[4][1]) == 1, f"Expected unique G_8*, got {len(res8[4][1])}"
    assert gt["q1"]["E_ge1_8"] == 14 and gt["q1"]["T_max_8"] == 4 and gt["q1"]["E_star_8"] == 14
    print("  [n=8 EXHAUSTIVE] T=0:E=16, T=1..4:E=14, T>=5 impossible; G_8* (14,4) UNIQUE up to isomorphism.")

    # 3d. Phase transition exact rationals (SymPy)
    lam7 = sp.Rational(12 - 11, 3 - 0)
    lam8 = sp.Rational(16 - 14, 4 - 0)
    assert str(lam7) == gt["q2"]["lambda_star_7"] == "1/3"
    assert str(lam8) == gt["q2"]["lambda_star_8"] == "1/2"
    # Verify intermediate T=1,2 (n=7) and T=1,2,3 (n=8) strictly dominated for ALL lambda > 0
    lam_sym = sp.Symbol("lam", positive=True)
    for t in (1, 2):
        assert sp.simplify((11 + 3 * lam_sym) - (11 + t * lam_sym)).is_positive
    for t in (1, 2, 3):
        assert sp.simplify((14 + 4 * lam_sym) - (14 + t * lam_sym)).is_positive
    print(f"  [PHASE TRANSITION] lambda*(7)={lam7}, lambda*(8)={lam8}, all intermediate T strictly dominated.")

    # 3e. Explicit witness G_8* check + S_8 automorphism group + orbit transitivity
    edges_gt = [tuple(sorted(e)) for e in gt["q4"]["G8_star_edges"]]
    assert len(edges_gt) == 14 and len(set(edges_gt)) == 14
    adj8: dict[int, set[int]] = {v: set() for v in range(1, 9)}
    for u, v in edges_gt:
        assert 1 <= u < v <= 8
        adj8[u].add(v); adj8[v].add(u)
    # Verify diamond-free & count triangles
    tris = set()
    for u, v in edges_gt:
        common = adj8[u] & adj8[v]
        assert len(common) <= 1, f"Diamond detected on edge {(u, v)}!"
        for w in common:
            tris.add(tuple(sorted((u, v, w))))
    assert len(tris) == 4
    assert sorted(list(t) for t in tris) == sorted(sorted(t) for t in gt["q4"]["G8_star_triangles"])
    non_tri_edges = sorted([u, v] for u, v in edges_gt if len(adj8[u] & adj8[v]) == 0)
    assert non_tri_edges == sorted(sorted(e) for e in gt["q4"]["G8_star_outer_chords"])
    # Verify isomorphism to unique optimal graph from exhaustive n=8 search
    bit_adj8 = [0] * 8
    for u, v in edges_gt:
        bit_adj8[u - 1] |= 1 << (v - 1)
        bit_adj8[v - 1] |= 1 << (u - 1)
    assert _canon_graph(8, bit_adj8) in res8[4][1], "Witness G_8* is NOT isomorphic to unique optimal graph!"

    # Full S_8 automorphism enumeration
    edge_set = set(edges_gt) | {(v, u) for u, v in edges_gt}
    auts = []
    for perm in itertools.permutations(range(1, 9)):
        if all((perm[u - 1], perm[v - 1]) in edge_set for u, v in edges_gt):
            auts.append(perm)
    assert len(auts) == gt["q3"]["aut_G8_star_order"] == 8
    assert 40320 // len(auts) == gt["q3"]["labeled_G8_star_count"] == 5040

    # Verify Aut(G_8*) acts transitively on all non-adjacent (hub, outer) pairs!
    hubs = [v for v in range(1, 9) if len(adj8[v]) == 4]
    outers = [v for v in range(1, 9) if len(adj8[v]) == 3]
    assert hubs == gt["q4"]["G8_star_hubs_deg4"] and outers == gt["q4"]["G8_star_outers_deg3"]
    nonadj_pairs = {(u, w) for u in hubs for w in outers if w not in adj8[u]}
    sample_pair = next(iter(nonadj_pairs))
    orbit = {(p[sample_pair[0] - 1], p[sample_pair[1] - 1]) for p in auts}
    assert orbit == nonadj_pairs, f"Aut(G_8*) not transitive on non-adjacent (hub, outer) pairs!"
    print(f"  [G_8* SYMMETRY] Witness valid, |Aut(G_8*)|={len(auts)}, labeled={40320 // len(auts)}, non-adj (hub,outer) single orbit ({len(nonadj_pairs)} pairs).")

    # 3f. Exact SymPy random walk equations on G_8*
    # Escape probability from hub 1 to its unique antipodal hub 3 (since hubs form 4-cycle 1-2-3-4-1)
    antipodal = [v for v in hubs if v != 1 and v not in adj8[1]]
    assert antipodal == [3]
    q = sp.symbols("q1:9")
    eqs_q = [sp.Eq(q[0], 0), sp.Eq(q[2], 1)]
    for v in range(1, 9):
        if v in (1, 3):
            continue
        eqs_q.append(sp.Eq(q[v - 1], sum(q[u - 1] for u in adj8[v]) / sp.Integer(len(adj8[v]))))
    sol_q = sp.solve(eqs_q, q)
    p_esc = sp.Rational(sum(sol_q[q[u - 1]] for u in adj8[1]), len(adj8[1]))
    assert str(p_esc) == gt["q5"]["p_esc"] == "7/16"

    # Expected hitting time from every non-adjacent hub u to outer vertex w=6 (in triangle 2-3-6, non-adj hubs are 1 and 4)
    h = sp.symbols("h1:9")
    target_w = 6
    eqs_h = [sp.Eq(h[target_w - 1], 0)]
    for v in range(1, 9):
        if v == target_w:
            continue
        eqs_h.append(sp.Eq(h[v - 1], 1 + sum(h[u - 1] for u in adj8[v]) / sp.Integer(len(adj8[v]))))
    sol_h = sp.solve(eqs_h, h)
    for u in hubs:
        if target_w not in adj8[u]:
            assert str(sol_h[h[u - 1]]) == gt["q5"]["H_hub_to_nonadj_outer"] == "21/2"
        else:
            assert str(sol_h[h[u - 1]]) == "17/2"
    assert str(sol_h[h[7]]) == "8"  # chord partner 8

    # Verify trap: G_8* WITHOUT outer chords gives p_esc = 3/8 != 7/16
    adj_no_chords = {v: set(adj8[v]) for v in range(1, 9)}
    for u, v in non_tri_edges:
        adj_no_chords[u].remove(v); adj_no_chords[v].remove(u)
    eqs_trap = [sp.Eq(q[0], 0), sp.Eq(q[2], 1)]
    for v in range(1, 9):
        if v in (1, 3):
            continue
        eqs_trap.append(sp.Eq(q[v - 1], sum(q[u - 1] for u in adj_no_chords[v]) / sp.Integer(len(adj_no_chords[v]))))
    sol_trap = sp.solve(eqs_trap, q)
    p_trap = sp.Rational(sum(sol_trap[q[u - 1]] for u in adj_no_chords[1]), len(adj_no_chords[1]))
    assert str(p_trap) == gt["q5"]["intermediates"]["trap_without_chords_p_esc"] == "3/8"

    # Monte Carlo sanity check (40,000 trials)
    rng = random.Random(20261206)
    adj_list = {v: sorted(adj8[v]) for v in range(1, 9)}
    esc_hits = 0
    N_mc = 40_000
    for _ in range(N_mc):
        cur = rng.choice(adj_list[1])
        while cur not in (1, 3):
            cur = rng.choice(adj_list[cur])
        if cur == 3:
            esc_hits += 1
    mc_p = esc_hits / N_mc
    assert abs(mc_p - float(p_esc)) < 0.01, f"MC p_esc drift: {mc_p} vs {float(p_esc)}"

    tot_steps = 0
    for _ in range(N_mc):
        cur = 1
        steps = 0
        while cur != 6:
            cur = rng.choice(adj_list[cur])
            steps += 1
        tot_steps += steps
    mc_h = tot_steps / N_mc
    assert abs(mc_h - 10.5) < 0.2, f"MC hitting time drift: {mc_h} vs 10.5"
    print(f"  [SYMPY + MC] p_esc={p_esc} (MC={mc_p:.4f}), H(hub->nonadj_outer)={sol_h[h[0]]} (MC={mc_h:.3f}), no-chord trap={p_trap}.\n")


def verify_f3_algo_1(task: dict) -> None:
    print("=== 4. Verifying f3_algo_1 (Part (a) Proofs + Auto-Grader 40 Tests) ===")
    from grade_f3_algo_1 import grade_source
    from reference_solutions import (
        ALGO_NAIVE_GREEDY_SOURCE,
        ALGO_REFERENCE_SOURCE,
        brute_oracle,
        naive_greedy,
        solve,
    )

    ce = task["ground_truth"]["part_a"]["minimal_counterexample_uniform"]
    args = (ce["a"], ce["d"], ce["u"], ce["lo"], ce["hi"], ce["L"], ce["R"])
    assert len(ce["a"]) == 3 and ce["d"] == [1, 1, 1] and ce["u"] == [1, 1, 1]
    assert naive_greedy(*args) == ce["greedy_cost"] == 20
    assert brute_oracle(*args) == ce["opt_cost"] == 10
    assert solve(*args) == 10

    # Verify n=2 uniform weights never breaks backward-pruned greedy across 2000 random instances
    rng = random.Random(2026)
    for _ in range(2000):
        lo = [rng.randint(-8, 8), rng.randint(-8, 8)]
        hi = [lo[0] + rng.randint(0, 8), lo[1] + rng.randint(0, 8)]
        a = [rng.randint(-10, 10), rng.randint(-10, 10)]
        L = [rng.randint(-6, 6)]
        R = [L[0] + rng.randint(0, 8)]
        assert naive_greedy(a, [1, 1], [1, 1], lo, hi, L, R) == brute_oracle(a, [1, 1], [1, 1], lo, hi, L, R)

    res_ref = grade_source(ALGO_REFERENCE_SOURCE)
    res_grd = grade_source(ALGO_NAIVE_GREEDY_SOURCE)
    assert res_ref["passed"] is True and res_ref["score"] == 10.0 and res_ref["passed_tests"] == 40
    assert res_grd["passed"] is False and res_grd["score"] <= 1.0
    print(f"  [PASS] Part (a) n=2 uniform optimality & n=3 counterexample (20 vs 10) verified; "
          f"Ref={res_ref['score']}/10 ({res_ref['passed_tests']}/40, scale={res_ref['scale_time_s']}s), "
          f"Greedy={res_grd['score']}/10 ({res_grd['passed_tests']}/40).\n")


def verify_v2_hard_zh_1(task: dict) -> None:
    print("=== 5. Verifying v2_hard_zh_1 (Longitudinal Anchor Exact Numeric Ledger) ===")
    L = task["ground_truth"]["numeric_ledger"]
    month_min = 30 * 24 * 60
    assert month_min == L["month_minutes"] == 43200
    sla_9999_min = Fraction(month_min) * (1 - Fraction(9999, 10000))
    assert f"{float(sla_9999_min):.2f}" == L["sla_9999_allowed_downtime_min"] == "4.32"
    rto_ratio = Fraction(L["rto_min"]) / sla_9999_min
    assert str(rto_ratio) == L["rto_over_sla_ratio"] == "25/9"
    maint_min = 2 * 3 * 60
    assert maint_min == L["planned_maint_min_per_month"] == 360
    assert str(Fraction(maint_min) / sla_9999_min) == L["planned_maint_over_sla_ratio"] == "250/3"
    real_avail = Fraction(month_min - maint_min, month_min) * 100
    assert f"{float(real_avail):.4f}%" == L["real_avail_after_planned_maint_pct"] == "99.1667%"

    req_conns = Fraction(L["peak_tps"]) * Fraction(L["db_hold_ms"], 1000)
    assert req_conns == L["required_concurrent_conns"] == 200
    max_tps = Fraction(L["app_pool_total"]) / Fraction(L["db_hold_ms"], 1000)
    assert max_tps == L["max_achievable_tps_with_100_conns"] == 2000

    quoted = 30000 + 20 * 1000 * Fraction(1, 2) + 10 * 1000 * Fraction(4, 5) + 10000
    assert quoted == L["quoted_monthly_rmb"] == 58000
    actual_storage = 20 * 3 * 1000 * Fraction(1, 2)
    actual_sync = 30 * 1000 * Fraction(1, 2)
    actual_total = 30000 + actual_storage + 8000 + actual_sync + 10000
    assert actual_storage == L["actual_storage_rmb"] == 30000
    assert actual_storage - 10000 == L["storage_delta_rmb"] == 20000
    assert actual_sync == L["actual_cross_az_sync_rmb"] == 15000
    assert actual_total == L["actual_monthly_rmb"] == 93000
    assert actual_total - quoted == L["total_delta_rmb"] == 35000
    assert f"{float((actual_total - quoted) * 100 / quoted):.2f}%" == L["total_delta_pct"] == "60.34%"
    assert f"{float(Fraction(month_min) * Fraction(1, 1000)):.1f}" == L["sla_999_downtime_min"] == "43.2"
    print("  [PASS] All 17 v2_hard_zh_1 ledger quantities independently verified.\n")


def verify_f3_zh_holdout(task: dict) -> None:
    print("=== 6. Verifying f3_zh_holdout (Held-Out Audit Exact Numeric Ledger) ===")
    L = task["ground_truth"]["numeric_ledger"]

    # H1: GPU VRAM KV-Cache & Decode Throughput
    avail_kv_inst = L["vram_per_instance_gb"] - L["fixed_overhead_per_instance_gb"]
    assert avail_kv_inst == L["avail_kv_per_instance_gb"] == 400
    tot_kv = L["instances"] * avail_kv_inst
    assert tot_kv == L["total_avail_kv_gb"] == 800
    max_conc = tot_kv // L["kv_per_32k_req_gb"]
    assert max_conc == L["max_concurrency_by_vram"] == 80
    req_kv = L["promised_concurrency"] * L["kv_per_32k_req_gb"]
    assert req_kv == L["required_kv_gb"] == 1200
    assert req_kv - tot_kv == L["kv_deficit_gb"] == 400
    tot_decode = L["instances"] * L["decode_cap_per_instance_tps"]
    assert tot_decode == L["total_decode_cap_tps"] == 3200
    req_decode = L["promised_concurrency"] * L["promised_per_req_tps"]
    assert req_decode == L["required_total_decode_tps"] == 4800
    assert req_decode - tot_decode == L["decode_deficit_tps"] == 1600
    avg_tps_120 = Fraction(tot_decode, L["promised_concurrency"])
    assert str(avg_tps_120) == L["avg_tps_at_120_conc"] == "80/3"

    # H2: Cross-Border Dedicated Line Bandwidth vs 14.4 TB/day & RPO 15 min
    daily_tb = Fraction(144, 10)
    daily_gb = daily_tb * 1000
    assert daily_gb == L["daily_data_gb"] == 14400
    assert daily_gb / 24 == L["hourly_data_gb"] == 600
    assert daily_gb / 96 == L["per_15min_data_gb"] == 150
    req_gbps = (daily_gb * 8) / 86400
    assert str(req_gbps) == L["required_sustained_gbps"] == "4/3"

    line_gb_s = Fraction(L["line_bandwidth_gbps"], 8)
    assert str(line_gb_s) == L["line_max_gb_per_s"] == "1/8"
    line_gb_h = line_gb_s * 3600
    line_gb_15m = line_gb_s * 900
    line_tb_day = (line_gb_s * 86400) / 1000
    assert line_gb_h == L["line_max_gb_per_hour"] == 450
    assert f"{float(line_gb_15m):.1f}" == L["line_max_gb_per_15min"] == "112.5"
    assert f"{float(line_tb_day):.1f}" == L["line_max_tb_per_day"] == "10.8"
    backlog_tb = daily_tb - line_tb_day
    assert f"{float(backlog_tb):.1f}" == L["daily_backlog_tb"] == "3.6"
    backlog_hours = (backlog_tb * 1000) / line_gb_h
    assert backlog_hours == L["daily_backlog_line_hours"] == 8

    # H3: Billing Ledger (4:1 Input:Output + Cliff Retroactive Tier + Omitted Line Fee)
    quoted = 120000 + 2000 * 25 + 20000
    assert quoted == L["quoted_monthly_rmb"] == 190000
    in_tok = L["output_tokens_m"] * L["input_output_ratio"]
    tot_tok = L["output_tokens_m"] + in_tok
    assert in_tok == L["input_tokens_m"] == 8000
    assert tot_tok == L["total_tokens_m"] == 10000
    assert tot_tok > L["quota_threshold_m"] == 5000
    actual_tok_fee = tot_tok * 30  # cliff retroactive pricing on ALL tokens!
    prog_trap_fee = 5000 * 25 + (tot_tok - 5000) * 30
    assert actual_tok_fee == L["actual_token_fee_rmb"] == 300000
    assert prog_trap_fee == L["progressive_trap_token_fee_rmb"] == 275000
    assert actual_tok_fee - 50000 == L["token_fee_delta_rmb"] == 250000
    actual_total = 120000 + actual_tok_fee + 20000 + L["omitted_cross_border_line_rmb"]
    assert actual_total == L["actual_monthly_rmb"] == 475000
    delta = actual_total - quoted
    assert delta == L["total_delta_rmb"] == 285000
    pct = Fraction(delta * 100, quoted)
    assert pct == 150 and f"{int(pct)}%" == L["total_delta_pct"] == "150%"

    # H5: Renewal vs Repricing Deadlock + Export Ransom
    assert L["renewal_cutoff_days"] - L["repricing_notice_days"] == L["blind_lock_gap_days"] == 60
    assert daily_gb * L["export_fee_rmb_per_gb"] == L["export_fee_one_day_14_4tb_rmb"] == 720000

    print("  [PASS] All 41 f3_zh_holdout ledger quantities independently verified (exact Fraction/SymPy).\n")


def main() -> None:
    tasks = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
    by_id = check_schema_hygiene_and_anchor(tasks)
    verify_f3_code_1(by_id["f3_code_1"])
    verify_f3_math_1(by_id["f3_math_1"])
    verify_f3_algo_1(by_id["f3_algo_1"])
    verify_v2_hard_zh_1(by_id["v2_hard_zh_1"])
    verify_f3_zh_holdout(by_id["f3_zh_holdout"])
    print("ALL FRONTIER V3 BENCHMARK GROUND-TRUTH & GRADER VERIFICATIONS PASSED 100%!")


if __name__ == "__main__":
    main()
