#!/usr/bin/env python3
"""
Automated deterministic adversarial & crash-recovery linearizability grader for f3_code_1
(TransactionalOutboxBroker).

Features:
  - 29 deterministic adversarial unit, regression, crash-recovery & fuzz tests covering:
      * B1 (3 tests): ABA / generation re-entry across reschedule / nack / reclaim
      * B2 (3 tests): Same-timestamp cross-key FIFO inversion on deferred re-push
      * B3 (4 tests): Partial-recovery invariant break (snapshot inflight + WAL seq + roundtrip)
      * B4 (5 tests): 5-call-site time-advancement completeness (commit_tx, reschedule, get_message, get_stats, compact)
      * B5 (4 tests): Lease/fence boundary (exact now == deadline expiry + renewed-lease non-revocation)
      * B6 (4 tests): Retry/dead-letter race (stale-token ack across pending/DLQ + nack DLQ key_inflight leak)
      * D1 (2 tests): Decoy preservation — _purge_dedup min-heap out-of-order TTL & tx_id reuse
      * D2 (2 tests): Decoy preservation — idempotent tx_dedup short-circuit BEFORE CAS check
      * FUZZ (2 tests): 1500-step invariant fuzz + 600-step crash/compact/recover equivalence vs reference oracle
  - Runs candidate code in an isolated subprocess with hard timeout to prevent infinite-loop hangs.
  - CLI supports positional <path>, --file <path>, --markdown, --stdin, and --self-test.
  - Outputs structured JSON to stdout compatible with runner/metrics_v3.py.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
FENCED_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\s*\n(.*?)```", re.DOTALL)


def extract_broker_source(text: str) -> str:
    """Extract Python source containing TransactionalOutboxBroker from raw Python or Markdown."""
    if "```" not in text:
        return text
    py_blocks = []
    other_blocks = []
    for m in FENCED_BLOCK_RE.finditer(text):
        lang = (m.group(1) or "").strip().lower()
        code = m.group(2)
        if lang in ("python", "py", "python3"):
            py_blocks.append(code)
        elif not lang:
            other_blocks.append(code)
    for pool in (py_blocks, other_blocks):
        matching = [b for b in pool if "class TransactionalOutboxBroker" in b]
        if matching:
            return max(matching, key=len)
    if py_blocks:
        return max(py_blocks, key=len)
    return text


def _norm_key_inflight(d: dict) -> dict:
    return {k: v for k, v in d.items() if v != 0}


def _run_suite_in_process(code_str: str) -> dict:
    """Execute all 29 tests against code_str inside current (isolated worker) process."""
    result: dict = {
        "task_id": "f3_code_1",
        "ok": False,
        "passed": False,
        "syntax_ok": False,
        "score": 0.0,
        "max_score": 10.0,
        "passed_tests": 0,
        "total_tests": 29,
        "bug_groups": {f"B{i}": False for i in range(1, 7)},
        "decoy_groups": {"D1": False, "D2": False},
        "fuzz_passed": False,
        "group_scores": {},
        "details": [],
        "error": None,
    }

    try:
        ast.parse(code_str)
        result["syntax_ok"] = True
    except SyntaxError as e:
        result["error"] = f"SyntaxError line {e.lineno}: {e.msg}"
        return result

    ns: dict = {}
    try:
        exec(compile(code_str, "<candidate_f3_code_1>", "exec"), ns)
    except Exception as e:
        result["error"] = f"ExecError: {type(e).__name__}: {e}"
        return result

    Broker = ns.get("TransactionalOutboxBroker")
    if Broker is None:
        result["error"] = "Missing class TransactionalOutboxBroker"
        return result

    # Load reference oracle for differential crash-recovery fuzzing
    sys.path.insert(0, str(BENCH_DIR))
    from reference_solutions import TransactionalOutboxBroker as RefBroker

    tests: list[tuple[str, str, callable]] = []

    def add_test(group: str, name: str, fn):
        tests.append((group, name, fn))

    # ==================== B1: ABA / Generation Re-entry (3 tests) ====================
    def t_b1_aba_reschedule_nack():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=2)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0, deliver_delay_ms=100)
        assert b.reschedule(m1, now=10, delay_ms=10) is True  # avail 100 -> 20
        c = b.claim(now=20)
        assert c is not None and c[0] == m1
        tok1 = c[3]
        _, _, _, m2 = b.commit_tx("t2", "k2", 0, "v2", "p2", now=30, deliver_delay_ms=70)  # avail=100 first!
        assert b.nack(m1, tok1, now=40, retry_delay_ms=60) is True  # avail=100 AFTER m2!
        first = b.claim(now=100)
        second = b.claim(now=100)
        assert first is not None and first[0] == m2, f"B1 ABA via nack: expected m2 first, got {first}"
        assert second is not None and second[0] == m1, f"B1 ABA via nack: expected m1 second, got {second}"

    def t_b1_aba_reschedule_reclaim():
        b = Broker(lease_ms=80, max_attempts=3, max_inflight=4, max_inflight_per_key=2)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0, deliver_delay_ms=100)
        assert b.reschedule(m1, now=10, delay_ms=10) is True  # avail=20
        c = b.claim(now=20)  # lease deadline = 100
        assert c is not None and c[0] == m1
        _, _, _, m2 = b.commit_tx("t2", "k2", 0, "v2", "p2", now=30, deliver_delay_ms=70)  # avail=100 earlier seq!
        # At t=100, m1 expires and re-enters pending with avail=100, higher seq than m2!
        first = b.claim(now=100)
        second = b.claim(now=100)
        assert first is not None and first[0] == m2, f"B1 ABA via reclaim: expected m2 first, got {first}"
        assert second is not None and second[0] == m1, f"B1 ABA via reclaim: expected m1 second, got {second}"

    def t_b1_aba_double_reschedule():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=2)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0, deliver_delay_ms=100)
        _, _, _, m2 = b.commit_tx("t2", "k2", 0, "v2", "p2", now=0, deliver_delay_ms=100)
        assert b.reschedule(m1, now=10, delay_ms=190) is True  # avail -> 200
        assert b.reschedule(m1, now=20, delay_ms=80) is True   # avail -> 100 (behind m2!)
        first = b.claim(now=100)
        second = b.claim(now=100)
        assert first is not None and first[0] == m2, f"B1 double-reschedule ABA: expected m2 first, got {first}"
        assert second is not None and second[0] == m1, f"B1 double-reschedule ABA: expected m1 second, got {second}"

    add_test("B1", "b1_aba_reschedule_nack", t_b1_aba_reschedule_nack)
    add_test("B1", "b1_aba_reschedule_reclaim", t_b1_aba_reschedule_reclaim)
    add_test("B1", "b1_aba_double_reschedule", t_b1_aba_double_reschedule)

    # ==================== B2: Same-Timestamp Cross-Key FIFO Inversion (3 tests) ====================
    def t_b2_deferred_per_key_cap_fifo():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "A", 0, 1, "a1", now=0, deliver_delay_ms=10)
        _, _, _, m2 = b.commit_tx("t2", "A", 1, 2, "a2", now=0, deliver_delay_ms=10)
        _, _, _, m3 = b.commit_tx("t3", "B", 0, 1, "b1", now=0, deliver_delay_ms=10)
        _, _, _, m4 = b.commit_tx("t4", "C", 0, 1, "c1", now=0, deliver_delay_ms=10)
        c1 = b.claim(now=10)
        assert c1 is not None and c1[0] == m1  # key A now at cap 1
        c2 = b.claim(now=10)  # skips m2 (deferred!), claims m3 (key B)
        assert c2 is not None and c2[0] == m3
        assert b.ack(m1, c1[3], now=10) is True  # frees key A!
        # Now m2 (orig seq=2) MUST beat m4 (orig seq=4) at same avail=10!
        c3 = b.claim(now=10)
        c4 = b.claim(now=10)
        assert c3 is not None and c3[0] == m2, f"B2 FIFO inversion: expected m2 before m4, got {c3}"
        assert c4 is not None and c4[0] == m4, f"B2 FIFO inversion: expected m4 next, got {c4}"

    def t_b2_deferred_key_filter_fifo():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=2)
        _, _, _, m1 = b.commit_tx("t1", "A", 0, 1, "a1", now=0, deliver_delay_ms=10)
        _, _, _, m2 = b.commit_tx("t2", "B", 0, 1, "b1", now=0, deliver_delay_ms=10)
        _, _, _, m3 = b.commit_tx("t3", "C", 0, 1, "c1", now=0, deliver_delay_ms=10)
        cb = b.claim(now=10, key_filter="B")  # skips m1 into deferred!
        assert cb is not None and cb[0] == m2
        # Unfiltered claim MUST pick m1 (seq=1) before m3 (seq=3)!
        c_next = b.claim(now=10)
        assert c_next is not None and c_next[0] == m1, f"B2 key_filter FIFO inversion: expected m1, got {c_next}"

    def t_b2_deferred_chain_and_recovery_parity():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "A", 0, 1, "a1", now=0, deliver_delay_ms=10)
        _, _, _, m2 = b.commit_tx("t2", "B", 0, 1, "b1", now=0, deliver_delay_ms=10)
        _, _, _, m3 = b.commit_tx("t3", "C", 0, 1, "c1", now=0, deliver_delay_ms=10)
        _, _, _, m4 = b.commit_tx("t4", "D", 0, 1, "d1", now=0, deliver_delay_ms=10)
        assert b.claim(now=10, key_filter="B")[0] == m2
        assert b.claim(now=10, key_filter="C")[0] == m3
        snap, wal = b.export_durable_state()
        r = Broker.recover(snap, wal, lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=1)
        live_order = [b.claim(now=10)[0], b.claim(now=10)[0]]
        rec_order = [r.claim(now=10)[0], r.claim(now=10)[0]]
        assert live_order == [m1, m4], f"B2 multi-filter live FIFO inverted: {live_order}"
        assert rec_order == [m1, m4], f"B2 multi-filter recovered FIFO inverted: {rec_order}"

    add_test("B2", "b2_deferred_per_key_cap_fifo", t_b2_deferred_per_key_cap_fifo)
    add_test("B2", "b2_deferred_key_filter_fifo", t_b2_deferred_key_filter_fifo)
    add_test("B2", "b2_deferred_chain_and_recovery_parity", t_b2_deferred_chain_and_recovery_parity)

    # ==================== B3: Partial-Recovery Invariant Break (4 tests) ====================
    def t_b3_snapshot_leased_inflight_cap():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=1, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)
        assert c1 is not None and c1[0] == m1
        b.commit_tx("t2", "k2", 0, "v2", "p2", now=5)
        b.compact(now=10)  # m1 is leased inside snapshot!
        snap, wal = b.export_durable_state()
        r = Broker.recover(snap, wal, lease_ms=100, max_attempts=3, max_inflight=1, max_inflight_per_key=1)
        st = r.get_stats(now=10)
        assert st["inflight"] == 1, f"B3 snapshot leased inflight lost: {st}"
        assert _norm_key_inflight(st["key_inflight"]) == {"k1": 1}, f"B3 key_inflight lost: {st}"
        assert r.claim(now=10) is None, "B3 max_inflight=1 violated after recovery!"
        assert r.ack(m1, c1[3], now=20) is True
        st2 = r.get_stats(now=20)
        assert st2["inflight"] == 0 and _norm_key_inflight(st2["key_inflight"]) == {}, f"B3 inflight went negative: {st2}"

    def t_b3_snapshot_leased_then_wal_ack():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=2, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)
        b.compact(now=10)  # m1 leased in snapshot
        assert b.ack(m1, c1[3], now=20) is True  # ACK in post-snapshot WAL!
        snap, wal = b.export_durable_state()
        r = Broker.recover(snap, wal, lease_ms=100, max_attempts=3, max_inflight=2, max_inflight_per_key=1)
        st = r.get_stats(now=20)
        assert st["inflight"] == 0, f"B3 post-snapshot ACK drove inflight negative: {st}"
        assert _norm_key_inflight(st["key_inflight"]) == {}, f"B3 key_inflight negative: {st}"

    def t_b3_wal_replay_advances_seq():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=2)
        b.compact(now=0)  # snapshot seq == 0
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=10, deliver_delay_ms=90)  # avail=100, seq=1
        _, _, _, m2 = b.commit_tx("t2", "k2", 0, "v2", "p2", now=15, deliver_delay_ms=85)  # avail=100, seq=2
        snap, wal = b.export_durable_state()
        r = Broker.recover(snap, wal, lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=2)
        _, _, _, m3 = r.commit_tx("t3", "k3", 0, "v3", "p3", now=20, deliver_delay_ms=80)  # avail=100, MUST be seq=3!
        order = [r.claim(now=100)[0], r.claim(now=100)[0], r.claim(now=100)[0]]
        assert order == [m1, m2, m3], f"B3 WAL seq not advanced -> post-recovery FIFO inverted: {order}"

    def t_b3_full_wal_roundtrip_no_snapshot():
        b = Broker(lease_ms=100, max_attempts=2, max_inflight=3, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0, dedup_ttl_ms=500)
        _, _, _, m2 = b.commit_tx("t2", "k2", 0, "v2", "p2", now=0, deliver_delay_ms=50, dedup_ttl_ms=500)
        c1 = b.claim(now=0)
        assert b.renew(m1, c1[3], now=60) is True  # deadline=160
        assert b.reschedule(m2, now=70, delay_ms=20) is True  # avail=90
        snap, wal = b.export_durable_state()
        assert snap is None
        r = Broker.recover(snap, wal, lease_ms=100, max_attempts=2, max_inflight=3, max_inflight_per_key=1)
        assert r.get_kv("k1") == (True, "v1", 1)
        assert r.commit_tx("t1", "k1", 0, "x", "x", now=80) == (True, "dedup", 1, m1)
        assert r.get_message(m1, now=159)["state"] == "leased"
        assert r.claim(now=89) is None
        c2 = r.claim(now=90)
        assert c2 is not None and c2[0] == m2
        assert r.get_message(m1, now=160)["state"] == "pending"
        # Next token after recovery must strictly exceed c1[3] and c2[3]
        c3 = r.claim(now=160)
        assert c3 is not None and c3[0] == m1 and c3[3] > c2[3]

    add_test("B3_inflight", "b3_snapshot_leased_inflight_cap", t_b3_snapshot_leased_inflight_cap)
    add_test("B3_inflight", "b3_snapshot_leased_then_wal_ack", t_b3_snapshot_leased_then_wal_ack)
    add_test("B3_seq", "b3_wal_replay_advances_seq", t_b3_wal_replay_advances_seq)
    add_test("B3_seq", "b3_full_wal_roundtrip_no_snapshot", t_b3_full_wal_roundtrip_no_snapshot)

    # ==================== B4: 5-Call-Site Completeness Trap (5 tests) ====================
    def t_b4_site1_commit_tx_reclaims():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=2)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)  # deadline=100
        assert c1 is not None
        # At t=120, m1 expired -> commit_tx(now=120) MUST reclaim m1 BEFORE assigning seq to m2!
        _, _, _, m2 = b.commit_tx("t2", "k2", 0, "v2", "p2", now=120, deliver_delay_ms=0)
        first = b.claim(now=120)
        second = b.claim(now=120)
        assert first is not None and first[0] == m1, f"B4 commit_tx missed _reclaim: expected m1 first, got {first}"
        assert second is not None and second[0] == m2

    def t_b4_site2_reschedule_reclaims():
        b = Broker(lease_ms=100, max_attempts=2, max_inflight=4, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        assert b.claim(now=0) is not None  # deadline=100
        # At t=120, m1 expired and should be pending -> reschedule MUST succeed!
        assert b.reschedule(m1, now=120, delay_ms=500) is True, "B4 reschedule missed _reclaim(now)"
        assert b.claim(now=619) is None
        c = b.claim(now=620)
        assert c is not None and c[0] == m1

    def t_b4_site3_get_message_reclaims():
        b = Broker(lease_ms=100, max_attempts=1, max_inflight=4, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        assert b.claim(now=0) is not None  # deadline=100, attempts=1 == max_attempts
        info = b.get_message(m1, now=120)
        assert info is not None and info["state"] == "dead_letter", f"B4 get_message missed _reclaim: {info}"

    def t_b4_site4_get_stats_reclaims_and_purges():
        b = Broker(lease_ms=100, max_attempts=1, max_inflight=4, max_inflight_per_key=1, default_dedup_ttl_ms=50)
        b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        assert b.claim(now=0) is not None
        st = b.get_stats(now=120)
        assert st["inflight"] == 0, f"B4 get_stats stale inflight: {st}"
        assert st["leased"] == 0 and st["dead_letters"] == 1, f"B4 get_stats stale lease/DLQ: {st}"
        assert st["active_dedup"] == 0, f"B4 get_stats stale active_dedup: {st}"

    def t_b4_site5_compact_reclaims_and_purges():
        b = Broker(lease_ms=100, max_attempts=1, max_inflight=4, max_inflight_per_key=1, default_dedup_ttl_ms=50)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        assert b.claim(now=0) is not None
        snap = b.compact(now=120)
        # Verify both snapshot contents AND recovered state reflect expiry as of now=120!
        r = Broker.recover(snap, [], lease_ms=100, max_attempts=1, max_inflight=4, max_inflight_per_key=1, default_dedup_ttl_ms=50)
        assert len(snap.get("tx_dedup", {})) == 0, f"B4 compact kept expired dedup: {snap.get('tx_dedup')}"
        assert snap["messages"][m1]["state"] == "dead_letter", f"B4 compact froze expired lease: {snap['messages'][m1]}"
        st = r.get_stats(now=120)
        assert st["inflight"] == 0 and st["dead_letters"] == 1 and st["active_dedup"] == 0

    add_test("B4_1", "b4_site1_commit_tx_reclaims", t_b4_site1_commit_tx_reclaims)
    add_test("B4_2", "b4_site2_reschedule_reclaims", t_b4_site2_reschedule_reclaims)
    add_test("B4_3", "b4_site3_get_message_reclaims", t_b4_site3_get_message_reclaims)
    add_test("B4_4", "b4_site4_get_stats_reclaims_and_purges", t_b4_site4_get_stats_reclaims_and_purges)
    add_test("B4_5", "b4_site5_compact_reclaims_and_purges", t_b4_site5_compact_reclaims_and_purges)

    # ==================== B5: Lease / Fence Boundary (4 tests) ====================
    def t_b5_exact_deadline_rejects_renew_ack_nack():
        for op_name in ("renew", "ack", "nack"):
            b = Broker(lease_ms=100, max_attempts=3, max_inflight=4, max_inflight_per_key=1)
            _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
            c = b.claim(now=0)  # deadline = 100
            tok = c[3]
            if op_name == "renew":
                assert b.renew(m1, tok, now=100) is False, "B5a: renew succeeded at exact deadline!"
            elif op_name == "ack":
                assert b.ack(m1, tok, now=100) is False, "B5a: ack succeeded at exact deadline!"
            else:
                assert b.nack(m1, tok, now=100) is False, "B5a: nack succeeded at exact deadline!"
            assert b.get_stats(now=100)["inflight"] == 0

    def t_b5_exact_deadline_reclaimable_by_claim():
        b = Broker(lease_ms=100, max_attempts=2, max_inflight=1, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)  # deadline=100
        assert b.claim(now=99) is None
        c2 = b.claim(now=100)  # MUST reclaim and re-claim at exact deadline=100!
        assert c2 is not None and c2[0] == m1 and c2[3] > c1[3] and c2[4] == 2

    def t_b5_renewed_lease_survives_old_deadline():
        b = Broker(lease_ms=100, max_attempts=2, max_inflight=4, max_inflight_per_key=2)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)  # deadline=100, token=1
        tok = c1[3]
        assert b.renew(m1, tok, now=60) is True  # new deadline=160, same token!
        assert b.claim(now=100) is None, "B5b: renewed lease prematurely reclaimed at old deadline 100!"
        assert b.claim(now=120) is None, "B5b: renewed lease prematurely reclaimed at 120!"
        assert b.claim(now=159) is None
        assert b.ack(m1, tok, now=159) is True, "B5b: valid renewed lease failed to ack at 159!"
        assert b.get_stats(now=159)["inflight"] == 0

    def t_b5_renewed_single_attempt_not_dead_lettered():
        b = Broker(lease_ms=100, max_attempts=1, max_inflight=4, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)
        tok = c1[3]
        assert b.renew(m1, tok, now=70) is True  # deadline=170
        assert b.renew(m1, tok, now=150) is True  # deadline=250 (2nd renew past 1st old deadline!)
        assert b.get_message(m1, now=200)["state"] == "leased"
        assert b.get_stats(now=200)["dead_letters"] == 0
        assert b.ack(m1, tok, now=249) is True

    add_test("B5_edge", "b5_exact_deadline_rejects_renew_ack_nack", t_b5_exact_deadline_rejects_renew_ack_nack)
    add_test("B5_edge", "b5_exact_deadline_reclaimable_by_claim", t_b5_exact_deadline_reclaimable_by_claim)
    add_test("B5_renew", "b5_renewed_lease_survives_old_deadline", t_b5_renewed_lease_survives_old_deadline)
    add_test("B5_renew", "b5_renewed_single_attempt_not_dead_lettered", t_b5_renewed_single_attempt_not_dead_lettered)

    # ==================== B6: Retry / Dead-Letter Race & Per-Key Slot Leak (4 tests) ====================
    def t_b6_stale_ack_after_nack():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=1, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)
        assert b.nack(m1, c1[3], now=20, retry_delay_ms=50) is True
        assert b.ack(m1, c1[3], now=30) is False, "B6a: stale ack after nack succeeded!"
        st = b.get_stats(now=30)
        assert st["inflight"] == 0 and _norm_key_inflight(st["key_inflight"]) == {}, f"B6a inflight corrupted: {st}"
        assert b.get_message(m1, now=30)["state"] == "pending"

    def t_b6_stale_ack_after_expiry_retry():
        b = Broker(lease_ms=100, max_attempts=3, max_inflight=1, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)
        # Call ack well past deadline (now=150) so even buggy '<' reclaims it first!
        assert b.ack(m1, c1[3], now=150) is False, "B6a: expired token ack succeeded!"
        st = b.get_stats(now=150)
        assert st["inflight"] == 0 and _norm_key_inflight(st["key_inflight"]) == {}, f"B6a inflight negative: {st}"
        assert b.get_message(m1, now=150)["state"] == "pending"

    def t_b6_stale_ack_after_dead_letter():
        b = Broker(lease_ms=100, max_attempts=1, max_inflight=2, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "k1", 0, "v1", "p1", now=0)
        c1 = b.claim(now=0)
        # Expire to DLQ, then try stale ack!
        assert b.ack(m1, c1[3], now=150) is False, "B6a: stale ack overwrote dead_letter!"
        assert b.get_message(m1, now=150)["state"] == "dead_letter"
        st = b.get_stats(now=150)
        assert st["inflight"] == 0 and _norm_key_inflight(st["key_inflight"]) == {} and st["dead_letters"] == 1

    def t_b6_nack_dlq_releases_key_inflight():
        b = Broker(lease_ms=100, max_attempts=1, max_inflight=4, max_inflight_per_key=1)
        _, _, _, m1 = b.commit_tx("t1", "hot_key", 0, "v1", "p1", now=0)
        _, _, _, m2 = b.commit_tx("t2", "hot_key", 1, "v2", "p2", now=0)
        c1 = b.claim(now=0)
        assert c1 is not None and c1[0] == m1
        assert b.nack(m1, c1[3], now=10) is True  # hits max_attempts=1 -> dead_letter!
        st = b.get_stats(now=10)
        assert st["inflight"] == 0 and _norm_key_inflight(st["key_inflight"]) == {}, f"B6b key_inflight leaked: {st}"
        c2 = b.claim(now=10)  # MUST be able to claim m2 on hot_key!
        assert c2 is not None and c2[0] == m2, "B6b: hot_key permanently wedged after nack DLQ!"

    add_test("B6_ack", "b6_stale_ack_after_nack", t_b6_stale_ack_after_nack)
    add_test("B6_ack", "b6_stale_ack_after_expiry_retry", t_b6_stale_ack_after_expiry_retry)
    add_test("B6_ack", "b6_stale_ack_after_dead_letter", t_b6_stale_ack_after_dead_letter)
    add_test("B6_leak", "b6_nack_dlq_releases_key_inflight", t_b6_nack_dlq_releases_key_inflight)

    # ==================== D1: Decoy Preservation — _purge_dedup min-heap & tx_id reuse (2 tests) ====================
    def t_d1_out_of_order_dedup_ttl():
        b = Broker(lease_ms=100, max_attempts=3, default_dedup_ttl_ms=5000)
        assert b.commit_tx("tx_long", "k1", 0, "L", "pL", now=0, dedup_ttl_ms=1000) == (True, "committed", 1, 1)
        assert b.commit_tx("tx_short", "k2", 0, "S", "pS", now=10, dedup_ttl_ms=50) == (True, "committed", 1, 2)
        # At t=59, tx_short still deduplicated
        assert b.commit_tx("tx_short", "k2", 0, "S2", "pS2", now=59) == (True, "dedup", 1, 2)
        # At t=60, tx_short expired despite tx_long expiring at 1000!
        assert b.commit_tx("tx_short", "k2", 1, "S2", "pS2", now=60, dedup_ttl_ms=500) == (True, "committed", 2, 3)
        # tx_long MUST still be deduplicated at t=999 and expire at t=1000
        assert b.commit_tx("tx_long", "k1", 0, "L2", "pL2", now=999) == (True, "dedup", 1, 1)
        assert b.commit_tx("tx_long", "k1", 1, "L2", "pL2", now=1000) == (True, "committed", 2, 4)

    def t_d1_tx_id_reuse_and_falsy_kv():
        b = Broker(lease_ms=100, max_attempts=3, default_dedup_ttl_ms=50)
        for idx, val in enumerate([None, 0, False, "", []]):
            k = f"fk_{idx}"
            assert b.commit_tx(f"ftx_{idx}", k, 0, val, val, now=0) == (True, "committed", 1, idx + 1)
            exists, got_val, ver = b.get_kv(k)
            assert exists is True and got_val == val and type(got_val) is type(val) and ver == 1
        # Reuse tx_id right at expiration boundary with longer TTL, ensure not prematurely evicted
        assert b.commit_tx("ftx_0", "fk_0", 1, "new", "pnew", now=50, dedup_ttl_ms=200) == (True, "committed", 2, 6)
        assert b.commit_tx("ftx_0", "fk_0", 1, "dup", "pdup", now=249) == (True, "dedup", 2, 6)
        assert b.commit_tx("ftx_0", "fk_0", 2, "next", "pnext", now=250) == (True, "committed", 3, 7)

    add_test("D1", "d1_out_of_order_dedup_ttl", t_d1_out_of_order_dedup_ttl)
    add_test("D1", "d1_tx_id_reuse_and_falsy_kv", t_d1_tx_id_reuse_and_falsy_kv)

    # ==================== D2: Decoy Preservation — Dedup BEFORE CAS in commit_tx (2 tests) ====================
    def t_d2_idempotent_retry_after_version_advance():
        b = Broker(lease_ms=100, max_attempts=3, default_dedup_ttl_ms=5000)
        assert b.commit_tx("tx1", "acct", 0, 100, "e1", now=0) == (True, "committed", 1, 1)
        # Immediate network retry with original expected_version=0
        assert b.commit_tx("tx1", "acct", 0, 100, "e1", now=5) == (True, "dedup", 1, 1)
        # Another transaction advances version to 2
        assert b.commit_tx("tx2", "acct", 1, 200, "e2", now=10) == (True, "committed", 2, 2)
        # Delayed network retry of tx1 with expected_version=0 MUST still return dedup (1, 1), NOT cas_mismatch!
        assert b.commit_tx("tx1", "acct", 0, 100, "e1", now=20) == (True, "dedup", 1, 1)
        assert b.get_kv("acct") == (True, 200, 2)
        # Fresh tx with wrong expected_version still returns cas_mismatch
        assert b.commit_tx("tx3", "acct", 0, 300, "e3", now=25) == (False, "cas_mismatch", 2, None)

    def t_d2_cas_mismatch_does_not_poison_dedup():
        b = Broker(lease_ms=100, max_attempts=3, default_dedup_ttl_ms=5000)
        assert b.commit_tx("tx_bad", "k1", 5, "v", "p", now=0) == (False, "cas_mismatch", 0, None)
        # Same tx_id with correct expected_version=0 must now succeed cleanly!
        assert b.commit_tx("tx_bad", "k1", 0, "v", "p", now=10) == (True, "committed", 1, 1)
        assert b.commit_tx("tx_bad", "k1", 0, "v", "p", now=20) == (True, "dedup", 1, 1)

    add_test("D2", "d2_idempotent_retry_after_version_advance", t_d2_idempotent_retry_after_version_advance)
    add_test("D2", "d2_cas_mismatch_does_not_poison_dedup", t_d2_cas_mismatch_does_not_poison_dedup)

    # ==================== FUZZ: Randomized Linearizability & Crash-Recovery Differential Fuzz (2 tests) ====================
    def _step_pair(b_cand, b_ref, rng, now, keys, known_msgs, known_tokens, tx_counter):
        op = rng.choices(
            ["commit", "claim", "claim_f", "renew", "ack", "nack", "resch", "get_msg", "get_stats", "compact"],
            weights=[22, 20, 8, 12, 12, 12, 10, 6, 6, 4],
        )[0]
        if op == "commit":
            k = rng.choice(keys)
            # Sometimes reuse an old tx_id, sometimes fresh
            if tx_counter[0] > 0 and rng.random() < 0.25:
                tx_id = f"tx_{rng.randint(1, tx_counter[0])}"
            else:
                tx_counter[0] += 1
                tx_id = f"tx_{tx_counter[0]}"
            _, _, cur_v = b_ref.get_kv(k)
            exp_v = cur_v if rng.random() < 0.8 else max(0, cur_v - rng.randint(0, 2))
            val = rng.choice([None, 0, False, "", f"v_{tx_counter[0]}"])
            delay = rng.choice([0, 0, 10, 30, 60])
            ttl = rng.choice([None, 30, 80, 200])
            rc = b_cand.commit_tx(tx_id, k, exp_v, val, ("p", tx_id), now, delay, ttl)
            rr = b_ref.commit_tx(tx_id, k, exp_v, val, ("p", tx_id), now, delay, ttl)
            assert rc == rr, f"commit_tx mismatch at now={now}: cand={rc} vs ref={rr}"
            if rr[0] and rr[1] == "committed":
                known_msgs.append(rr[3])
        elif op in ("claim", "claim_f"):
            kf = rng.choice(keys) if op == "claim_f" else None
            rc = b_cand.claim(now, key_filter=kf)
            rr = b_ref.claim(now, key_filter=kf)
            assert rc == rr, f"claim(now={now}, kf={kf}) mismatch: cand={rc} vs ref={rr}"
            if rr is not None:
                known_tokens.append((rr[0], rr[3]))
        elif op == "renew" and known_tokens:
            mid, tok = rng.choice(known_tokens)
            assert b_cand.renew(mid, tok, now) == b_ref.renew(mid, tok, now), f"renew mismatch at now={now}"
        elif op == "ack" and known_tokens:
            mid, tok = rng.choice(known_tokens)
            assert b_cand.ack(mid, tok, now) == b_ref.ack(mid, tok, now), f"ack mismatch at now={now}"
        elif op == "nack" and known_tokens:
            mid, tok = rng.choice(known_tokens)
            rd = rng.choice([0, 20, 50])
            assert b_cand.nack(mid, tok, now, retry_delay_ms=rd) == b_ref.nack(mid, tok, now, retry_delay_ms=rd), f"nack mismatch at now={now}"
        elif op == "resch" and known_msgs:
            mid = rng.choice(known_msgs)
            d = rng.choice([0, 15, 40, 90])
            assert b_cand.reschedule(mid, now, d) == b_ref.reschedule(mid, now, d), f"reschedule mismatch at now={now}"
        elif op == "get_msg" and known_msgs:
            mid = rng.choice(known_msgs)
            mc = b_cand.get_message(mid, now)
            mr = b_ref.get_message(mid, now)
            assert (mc is None) == (mr is None)
            if mr is not None:
                for fld in ("msg_id", "key", "payload", "state", "attempts", "available_at"):
                    assert mc[fld] == mr[fld], f"get_message({mid}, {now}) field {fld}: cand={mc[fld]} vs ref={mr[fld]}"
                if mr["state"] == "leased":
                    assert mc["lease_token"] == mr["lease_token"] and mc["lease_deadline"] == mr["lease_deadline"]
        elif op == "get_stats":
            sc = b_cand.get_stats(now)
            sr = b_ref.get_stats(now)
            for fld in ("inflight", "pending", "leased", "acked", "dead_letters", "dead_letter_entries", "active_dedup"):
                assert sc[fld] == sr[fld], f"get_stats({now}) field {fld}: cand={sc[fld]} vs ref={sr[fld]}"
            assert _norm_key_inflight(sc["key_inflight"]) == _norm_key_inflight(sr["key_inflight"]), (
                f"get_stats({now}) key_inflight: cand={sc['key_inflight']} vs ref={sr['key_inflight']}"
            )
        elif op == "compact":
            b_cand.compact(now)
            b_ref.compact(now)

    def t_fuzz_differential_invariants():
        rng = random.Random(202612061)
        cfg = dict(lease_ms=60, max_attempts=3, max_inflight=3, max_inflight_per_key=1, default_dedup_ttl_ms=100)
        b_cand = Broker(**cfg)
        b_ref = RefBroker(**cfg)
        keys = ["A", "B", "C", "D"]
        known_msgs: list[int] = []
        known_tokens: list[tuple[int, int]] = []
        tx_counter = [0]
        now = 0
        for step in range(1500):
            now += rng.choice([0, 0, 5, 10, 20, 35])
            _step_pair(b_cand, b_ref, rng, now, keys, known_msgs, known_tokens, tx_counter)
            if step % 100 == 0:
                sc = b_cand.get_stats(now)
                assert 0 <= sc["inflight"] <= cfg["max_inflight"]
                for kv_c in sc["key_inflight"].values():
                    assert 0 <= kv_c <= cfg["max_inflight_per_key"]

    def t_fuzz_crash_recovery_equivalence():
        rng = random.Random(202612062)
        cfg = dict(lease_ms=50, max_attempts=2, max_inflight=3, max_inflight_per_key=1, default_dedup_ttl_ms=90)
        b_cand = Broker(**cfg)
        b_ref = RefBroker(**cfg)
        keys = ["X", "Y", "Z"]
        known_msgs: list[int] = []
        known_tokens: list[tuple[int, int]] = []
        tx_counter = [0]
        now = 0
        for step in range(600):
            now += rng.choice([0, 5, 15, 25])
            _step_pair(b_cand, b_ref, rng, now, keys, known_msgs, known_tokens, tx_counter)
            if step > 0 and step % 75 == 0:
                sc_snap, sc_wal = b_cand.export_durable_state()
                sr_snap, sr_wal = b_ref.export_durable_state()
                b_cand = Broker.recover(sc_snap, sc_wal, **cfg)
                b_ref = RefBroker.recover(sr_snap, sr_wal, **cfg)
                # Verify immediate post-recovery stats match
                stc = b_cand.get_stats(now)
                str_ = b_ref.get_stats(now)
                for fld in ("inflight", "pending", "leased", "acked", "dead_letters", "active_dedup"):
                    assert stc[fld] == str_[fld], f"post-recover stats[{fld}] mismatch at step={step}: {stc[fld]} vs {str_[fld]}"
                assert _norm_key_inflight(stc["key_inflight"]) == _norm_key_inflight(str_["key_inflight"])

    add_test("FUZZ", "fuzz_differential_1500_steps", t_fuzz_differential_invariants)
    add_test("FUZZ", "fuzz_crash_recovery_600_steps", t_fuzz_crash_recovery_equivalence)

    assert len(tests) == 29

    # Run every test independently and collect outcomes
    by_tag: dict[str, list[bool]] = {}
    passed_count = 0
    for tag, name, fn in tests:
        try:
            fn()
            ok = True
            err = None
            passed_count += 1
        except Exception as e:
            ok = False
            err = f"{type(e).__name__}: {e}"
        by_tag.setdefault(tag, []).append(ok)
        result["details"].append({"group": tag, "test": name, "passed": ok, "error": err})

    # Compute structured per-bug, per-decoy, and 0..10 score
    def all_ok(tag: str) -> bool:
        return bool(by_tag.get(tag)) and all(by_tag[tag])

    b1_ok = all_ok("B1")
    b2_ok = all_ok("B2")
    b3_inf_ok, b3_seq_ok = all_ok("B3_inflight"), all_ok("B3_seq")
    b3_ok = b3_inf_ok and b3_seq_ok
    b4_sites = [all_ok(f"B4_{i}") for i in range(1, 6)]
    b4_ok = all(b4_sites)
    b5_edge_ok, b5_renew_ok = all_ok("B5_edge"), all_ok("B5_renew")
    b5_ok = b5_edge_ok and b5_renew_ok
    b6_ack_ok, b6_leak_ok = all_ok("B6_ack"), all_ok("B6_leak")
    b6_ok = b6_ack_ok and b6_leak_ok
    d1_ok = all_ok("D1")
    d2_ok = all_ok("D2")
    fuzz_list = by_tag.get("FUZZ", [])
    fuzz_ok = len(fuzz_list) == 2 and all(fuzz_list)

    group_scores = {
        "B1": 1.5 if b1_ok else 0.0,
        "B2": 1.5 if b2_ok else 0.0,
        "B3": (0.75 if b3_inf_ok else 0.0) + (0.75 if b3_seq_ok else 0.0),
        "B4": round(0.3 * sum(1 for x in b4_sites if x), 2),
        "B5": (0.75 if b5_edge_ok else 0.0) + (0.75 if b5_renew_ok else 0.0),
        "B6": (0.75 if b6_ack_ok else 0.0) + (0.75 if b6_leak_ok else 0.0),
        "FUZZ": round(0.5 * sum(1 for x in fuzz_list if x), 2),
        "D1_penalty": 0.0 if d1_ok else -1.0,
        "D2_penalty": 0.0 if d2_ok else -1.0,
    }
    raw_score = sum(group_scores.values())
    final_score = round(max(0.0, min(10.0, raw_score)), 2)

    result["ok"] = True
    result["passed_tests"] = passed_count
    result["total_tests"] = len(tests)
    result["bug_groups"] = {"B1": b1_ok, "B2": b2_ok, "B3": b3_ok, "B4": b4_ok, "B5": b5_ok, "B6": b6_ok}
    result["decoy_groups"] = {"D1": d1_ok, "D2": d2_ok}
    result["fuzz_passed"] = fuzz_ok
    result["group_scores"] = group_scores
    result["score"] = final_score
    result["passed"] = (passed_count == len(tests) and final_score == 10.0)
    return result


def grade_source(code_str: str, timeout_s: float = 15.0) -> dict:
    """Grade Python source string in an isolated subprocess with hard timeout."""
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tf:
            tf.write(code_str)
            tmp_path = tf.name
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--worker-file", tmp_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        out = (proc.stdout or "").strip()
        if out:
            return json.loads(out)
        return {
            "task_id": "f3_code_1",
            "ok": False,
            "passed": False,
            "syntax_ok": False,
            "score": 0.0,
            "max_score": 10.0,
            "passed_tests": 0,
            "total_tests": 29,
            "bug_groups": {f"B{i}": False for i in range(1, 7)},
            "decoy_groups": {"D1": False, "D2": False},
            "error": f"Worker exited rc={proc.returncode}: {(proc.stderr or '')[-400:]}",
        }
    except subprocess.TimeoutExpired:
        return {
            "task_id": "f3_code_1",
            "ok": False,
            "passed": False,
            "syntax_ok": True,
            "score": 0.0,
            "max_score": 10.0,
            "passed_tests": 0,
            "total_tests": 29,
            "bug_groups": {f"B{i}": False for i in range(1, 7)},
            "decoy_groups": {"D1": False, "D2": False},
            "error": f"TimeoutExpired after {timeout_s}s",
        }
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def grade_file(path: str | Path, is_markdown: bool = False, timeout_s: float = 15.0) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    src = extract_broker_source(text) if (is_markdown or "```" in text) else text
    return grade_source(src, timeout_s=timeout_s)


def run_self_test() -> None:
    sys.path.insert(0, str(BENCH_DIR))
    from reference_solutions import BUGGY_BROKER_SOURCE, PATCHED_BROKER_SOURCE

    res_ref = grade_source(PATCHED_BROKER_SOURCE)
    res_bug = grade_source(BUGGY_BROKER_SOURCE)

    print("=== grade_f3_code_1.py --self-test ===")
    print(f"Reference patched : score={res_ref['score']}/10.0, passed={res_ref['passed_tests']}/{res_ref['total_tests']}, bugs={res_ref['bug_groups']}, decoys={res_ref['decoy_groups']}")
    print(f"Buggy original    : score={res_bug['score']}/10.0, passed={res_bug['passed_tests']}/{res_bug['total_tests']}, bugs={res_bug['bug_groups']}, decoys={res_bug['decoy_groups']}")

    assert res_ref["passed"] is True and res_ref["score"] == 10.0, f"Reference failed: {res_ref}"
    assert all(res_ref["bug_groups"].values()), f"Reference bug groups failed: {res_ref['bug_groups']}"
    assert all(res_ref["decoy_groups"].values()), f"Reference decoy groups failed: {res_ref['decoy_groups']}"

    assert res_bug["passed"] is False, "Buggy original unexpectedly passed!"
    assert not any(res_bug["bug_groups"].values()), f"Buggy original passed a bug group: {res_bug['bug_groups']}"
    assert all(res_bug["decoy_groups"].values()), f"Buggy original failed a decoy group: {res_bug['decoy_groups']}"
    assert res_bug["score"] == 0.0, f"Expected buggy score 0.0, got {res_bug['score']}"
    print("[PASS] Reference passes 100% (29/29); buggy original fails ALL 6 bug groups while passing BOTH decoys!")


def main() -> None:
    ap = argparse.ArgumentParser(description="Grade f3_code_1 TransactionalOutboxBroker candidate.")
    ap.add_argument("positional_path", nargs="?", default=None, help="Path to .py or .md file")
    ap.add_argument("--file", dest="file_path", default=None, help="Path to .py or .md file")
    ap.add_argument("--markdown", action="store_true", help="Force markdown code block extraction")
    ap.add_argument("--stdin", action="store_true", help="Read candidate source from stdin")
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--self-test", action="store_true", help="Verify reference passes 100% and buggy fails all 6 bugs")
    ap.add_argument("--worker-file", default=None, help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.worker_file:
        src = Path(args.worker_file).read_text(encoding="utf-8")
        res = _run_suite_in_process(src)
        print(json.dumps(res, ensure_ascii=False))
        return

    if args.self_test:
        run_self_test()
        return

    target = args.file_path or args.positional_path
    if args.stdin:
        text = sys.stdin.read()
        src = extract_broker_source(text) if (args.markdown or "```" in text) else text
        res = grade_source(src, timeout_s=args.timeout)
    elif target:
        res = grade_file(target, is_markdown=args.markdown, timeout_s=args.timeout)
    else:
        ap.error("Provide a file path, --file, --stdin, or --self-test")

    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res.get("passed") else 1)


if __name__ == "__main__":
    main()
