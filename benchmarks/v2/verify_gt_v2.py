#!/usr/bin/env python3
"""
Empirical & mathematical Ground Truth verification script for Phase 2 CoT Language Benchmark (v2).
Reads tasks_v2.json directly, validates schema/hygiene/line-counts/word-counts,
empirically reproduces all 5 coupled bugs + proves both decoys on hard_code_1 (plus verifies minimal fix),
double-verifies hard_logic_1 (exact 4x16 rational Simplex LP + SymPy strict uniqueness proof + 500k Monte Carlo + trap checks),
double-verifies hard_logic_2 (exhaustive 2^16 + GF(2) exact solver for n=4,6,8 + proof lemma + MC + explicit witnesses),
and verifies hard_zh_1's complete numeric ledger and wording hygiene.
"""

from __future__ import annotations

import heapq
import json
import random
import re
import sys
from fractions import Fraction
from pathlib import Path

import sympy as sp

BENCH_DIR = Path(__file__).resolve().parent
TASKS_PATH = BENCH_DIR / "tasks_v2.json"


def extract_fenced_code(prompt: str, lang: str) -> str:
    m = re.search(rf"```{re.escape(lang)}\n(.*?)\n```", prompt, flags=re.S)
    assert m is not None, f"Could not find ```{lang} block in prompt"
    return m.group(1)


def check_schema_and_hygiene(tasks: list[dict]) -> dict[str, dict]:
    print("=== 1. Schema, Counts & Zero-Contamination Hygiene Check ===")
    assert len(tasks) == 4, f"Expected 4 tasks, got {len(tasks)}"
    by_id = {}
    tracks = {"code": 0, "logic": 0, "zh": 0}
    forbidden_terms = [
        "思维链",
        "chain of thought",
        "chain-of-thought",
        "cot",
        "用中文思考",
        "中文思考",
        "英文思考",
        "请用中文推理",
        "输出思考过程",
        "lang_rule",
    ]
    for t in tasks:
        for req_key in ("id", "track", "title", "prompt", "ground_truth", "key_points", "decoys"):
            assert req_key in t, f"Task missing required key {req_key}: {t.get('id')}"
        assert t["id"] not in by_id, f"Duplicate task id: {t['id']}"
        by_id[t["id"]] = t
        tracks[t["track"]] += 1
        pl = t["prompt"].lower()
        for bad in forbidden_terms:
            assert bad not in pl, f"Contamination term '{bad}' found in {t['id']} prompt!"

    assert tracks == {"code": 1, "logic": 2, "zh": 1}, f"Unexpected track counts: {tracks}"

    code_src = extract_fenced_code(by_id["hard_code_1"]["prompt"], "python")
    n_lines = len(code_src.splitlines())
    print(f"  hard_code_1 code line count = {n_lines} (target 65..85)")
    assert 65 <= n_lines <= 85, f"hard_code_1 line count {n_lines} outside 65..85"
    assert f"共 {n_lines} 行" in by_id["hard_code_1"]["prompt"], f"Prompt line count mismatch (actual {n_lines})"

    m_doc = re.search(r"---\n(.*?)\n---", by_id["hard_zh_1"]["prompt"], flags=re.S)
    assert m_doc is not None, "Could not extract contract body from hard_zh_1"
    doc = m_doc.group(1)
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", doc))
    print(f"  hard_zh_1 embedded contract CJK chars = {cjk_count} (target 900..1100)")
    assert 900 <= cjk_count <= 1100, f"hard_zh_1 CJK count {cjk_count} outside 900..1100"

    assert len(by_id["hard_code_1"]["decoys"]) == 2
    assert len(by_id["hard_zh_1"]["decoys"]) == 2
    print("  [PASS] Schema, counts, decoys, and zero-contamination checks passed.\n")
    return by_id


def verify_hard_code_1(code_src: str) -> None:
    print("=== 2. Empirical Verification of hard_code_1 (FencedLeaseQueue: 5 Bugs + 2 Decoys + Fix) ===")
    ns: dict = {}
    exec(code_src, ns)
    FencedLeaseQueue = ns["FencedLeaseQueue"]

    # --- Repro B1: renew preserves token, _reclaim ignores deadline -> premature revocation ---
    q = FencedLeaseQueue(lease_ms=100, max_attempts=2, max_inflight=4)
    assert q.enqueue("j1", "payload1", now=0) is True
    jid, payload, tok1 = q.claim(now=0)
    assert (jid, payload, tok1) == ("j1", "payload1", 1)
    # Renew at t=60 -> deadline becomes 160 (same token=1)
    assert q.renew("j1", tok1, now=60) is True
    assert q.jobs["j1"]["deadline"] == 160
    # At t=100 (60ms BEFORE renewed deadline 160!), claim(100) pops stale (100, 1, 'j1') and revokes valid lease!
    dup = q.claim(now=100)
    assert dup == ("j1", "payload1", 2), f"B1 repro failed: expected premature duplicate claim, got {dup}"
    # Also verify max_attempts=1 prematurely dead-letters an actively renewed job!
    q_one = FencedLeaseQueue(lease_ms=100, max_attempts=1)
    q_one.enqueue("j_one", "p", now=0)
    _, _, t_one = q_one.claim(now=0)
    assert q_one.renew("j_one", t_one, now=60) is True
    assert q_one.claim(now=100) is None
    assert len(q_one.dead_letters) == 1 and q_one.dead_letters[0][0] == "j_one"
    print("  [B1] REPRODUCED (validly renewed lease prematurely revoked at old deadline -> split-brain & premature DLQ)")

    # --- Repro B2: reschedule lazy heap entry -> claim ignores seq/available_at and claims early ---
    # Path A: reschedule pushes job LATER (100 -> 520), stale (100, 1, 'j1') fires at t=100!
    q = FencedLeaseQueue(lease_ms=100, max_attempts=3)
    assert q.enqueue("j1", "p1", now=0, delay_ms=100) is True
    assert q.reschedule("j1", now=20, delay_ms=500) is True  # new available_at = 520
    early = q.claim(now=100)
    assert early == ("j1", "p1", 1), f"B2a repro failed: expected premature claim at t=100, got {early}"
    # Path B: reschedule moves job EARLIER (500 -> 20), claimed at 20, nacked to 1000 -> stale (500) fires at 500!
    q2 = FencedLeaseQueue(lease_ms=100, max_attempts=3)
    assert q2.enqueue("j2", "p2", now=0, delay_ms=500) is True
    assert q2.reschedule("j2", now=10, delay_ms=10) is True  # avail=20
    _, _, tok = q2.claim(now=20)
    assert q2.nack("j2", tok, now=30, retry_delay_ms=1000) is True  # retry at 1030
    early2 = q2.claim(now=500)
    assert early2 == ("j2", "p2", 2), f"B2b repro failed: expected stale 500 entry to fire early, got {early2}"
    print("  [B2] REPRODUCED (stale ready entry after reschedule claims job 420ms early & fires again after nack)")

    # --- Repro B3: per-job dedup_ttl_ms breaks FIFO dict order in _purge_done (head-of-line blocking) ---
    q = FencedLeaseQueue(lease_ms=100, max_attempts=3, default_dedup_ttl_ms=5000)
    assert q.enqueue("j_long", "L", now=0, dedup_ttl_ms=1000) is True
    assert q.enqueue("j_short", "S", now=0, dedup_ttl_ms=50) is True
    _, _, tl = q.claim(now=0)
    _, _, ts = q.claim(now=0)
    assert q.ack("j_long", tl, "resL", now=10) is True   # expires at 1010 (front of dict)
    assert q.ack("j_short", ts, "resS", now=20) is True  # expires at 70 (behind j_long)
    # At t=100, j_short expired 30ms ago! Both enqueue and get_result must treat j_short as expired, but fail!
    assert q.enqueue("j_short", "S2", now=100) is False, "B3 repro expected expired j_short blocked by j_long"
    assert q.get_result("j_short", now=100) == (True, "resS"), "B3 repro expected stale expired result returned"
    print("  [B3] REPRODUCED (long-TTL head blocks _purge_done -> expired j_short rejected on enqueue & returns stale result)")

    # --- Repro B4: enqueue & reschedule omit _reclaim(now) ---
    # 4a: max_attempts=1 expired at t=100 should be dead-lettered; enqueue at t=120 falsely returns False
    q = FencedLeaseQueue(lease_ms=100, max_attempts=1)
    assert q.enqueue("j1", "p1", now=0) is True
    assert q.claim(now=0) == ("j1", "p1", 1)
    assert q.enqueue("j1", "p2", now=120) is False, "B4a repro expected enqueue to fail on un-reclaimed expired DLQ job"
    # 4b: max_attempts=2 expired at t=100 should be 'queued'; reschedule at t=120 falsely returns False
    q2 = FencedLeaseQueue(lease_ms=100, max_attempts=2)
    assert q2.enqueue("j2", "p1", now=0) is True
    assert q2.claim(now=0) == ("j2", "p1", 1)
    assert q2.reschedule("j2", now=120, delay_ms=500) is False, "B4b repro expected reschedule to fail on un-reclaimed job"
    print("  [B4] REPRODUCED (missing _reclaim(now) in enqueue & reschedule blocks re-enqueue and reschedule of expired jobs)")

    # --- Repro B5: _reclaim/nack keep stale token + ack omits state=='leased' -> expired/nacked ack succeeds & inflight=-1 ---
    # 5a: Expired lease self-reclaimed inside ack(), yet ack STILL succeeds and drives inflight to -1!
    q = FencedLeaseQueue(lease_ms=100, max_attempts=3, max_inflight=1)
    assert q.enqueue("j1", "p1", now=0) is True
    _, _, tok1 = q.claim(now=0)
    assert q.inflight == 1
    assert q.ack("j1", tok1, "stale_ok", now=100) is True, "B5a repro expected expired ack to falsely succeed!"
    assert q.inflight == -1, f"B5a repro expected inflight=-1, got {q.inflight}"
    # Because inflight == -1 with max_inflight == 1, we can now claim TWO jobs simultaneously!
    q.enqueue("j2", "p2", now=101)
    q.enqueue("j3", "p3", now=101)
    assert q.claim(now=101)[0] == "j2"
    assert q.claim(now=101)[0] == "j3"  # VIOLATES max_inflight=1!
    # 5b: nack then stale ack before next claim -> falsely succeeds & inflight=-1!
    q2 = FencedLeaseQueue(lease_ms=100, max_attempts=3, max_inflight=1)
    q2.enqueue("j1", "p1", now=0)
    _, _, t1 = q2.claim(now=0)
    assert q2.nack("j1", t1, now=20, retry_delay_ms=50) is True
    assert q2.inflight == 0
    assert q2.ack("j1", t1, "dup_after_nack", now=30) is True
    assert q2.inflight == -1
    print("  [B5] REPRODUCED (expired/nacked old token still acks successfully and corrupts inflight to -1, breaking max_inflight)")

    # --- Verify Decoy D1: get_result `if entry` works 100% for all falsy results ---
    q = FencedLeaseQueue(lease_ms=100, max_attempts=3, default_dedup_ttl_ms=5000)
    for idx, falsy_val in enumerate([None, 0, False, "", [], {}]):
        jid = f"falsy_{idx}"
        assert q.enqueue(jid, "p", now=0) is True
        _, _, tok = q.claim(now=0)
        assert q.ack(jid, tok, falsy_val, now=10) is True
        found, res = q.get_result(jid, now=20)
        assert found is True and res == falsy_val and type(res) is type(falsy_val), f"D1 failed for {falsy_val!r}"
    assert q.get_result("missing", now=20) == (False, None)
    print("  [D1 DECOY VERIFIED] get_result `if entry` handles None, 0, False, '', [], {} with 100% accuracy")

    # --- Verify Decoy D2: attempts >= max_attempts has ZERO off-by-one for max_attempts = 1, 2, 3 ---
    for max_att in (1, 2, 3):
        # Via lease expiry
        q = FencedLeaseQueue(lease_ms=100, max_attempts=max_att)
        q.enqueue("j", "p", now=0)
        claims = 0
        t = 0
        while True:
            got = q.claim(now=t)
            if got is None:
                break
            claims += 1
            t += 100  # let lease expire
        assert claims == max_att, f"D2 expiry failed for max_attempts={max_att}: got {claims}"
        assert len(q.dead_letters) == 1
        # Via explicit nack
        qn = FencedLeaseQueue(lease_ms=100, max_attempts=max_att)
        qn.enqueue("j", "p", now=0)
        nclaims = 0
        for step in range(max_att + 2):
            got = qn.claim(now=step * 10)
            if got is None:
                break
            nclaims += 1
            assert qn.nack(got[0], got[2], now=step * 10 + 5, retry_delay_ms=0) is True
        assert nclaims == max_att, f"D2 nack failed for max_attempts={max_att}: got {nclaims}"
        assert len(qn.dead_letters) == 1
    print("  [D2 DECOY VERIFIED] claim() + attempts >= max_attempts executes strictly max_attempts times (1, 2, 3)")

    # --- Verify Minimal Fixed Implementation passes ALL B1..B5 + D1..D2 + randomized invariants ---
    class FixedFencedLeaseQueue:
        def __init__(self, lease_ms=1000, max_attempts=3, max_inflight=4, default_dedup_ttl_ms=5000):
            self.lease_ms, self.max_attempts = lease_ms, max_attempts
            self.max_inflight, self.default_dedup_ttl_ms = max_inflight, default_dedup_ttl_ms
            self.jobs, self.ready, self.leases = {}, [], []
            self.done, self.done_exp, self.dead_letters = {}, [], []
            self.inflight = self.seq = self.next_token = 0

        def _purge_done(self, now: int) -> None:
            while self.done_exp and self.done_exp[0][0] <= now:
                exp, jid = heapq.heappop(self.done_exp)
                entry = self.done.get(jid)
                if entry and entry[1] == exp:
                    del self.done[jid]

        def _reclaim(self, now: int) -> None:
            while self.leases and self.leases[0][0] <= now:
                deadline, token, jid = heapq.heappop(self.leases)
                job = self.jobs.get(jid)
                if not job or job["state"] != "leased" or job["token"] != token or job["deadline"] != deadline:
                    continue
                self.inflight -= 1
                if job["attempts"] >= self.max_attempts:
                    del self.jobs[jid]
                    self.dead_letters.append((jid, job["payload"], deadline))
                else:
                    job["state"], job["token"], job["available_at"] = "queued", 0, now
                    self.seq += 1
                    job["ready_seq"] = self.seq
                    heapq.heappush(self.ready, (now, self.seq, jid))

        def enqueue(self, job_id: str, payload: object, now: int, delay_ms: int = 0, dedup_ttl_ms: int | None = None) -> bool:
            self._reclaim(now)
            self._purge_done(now)
            if job_id in self.jobs or job_id in self.done:
                return False
            ttl = self.default_dedup_ttl_ms if dedup_ttl_ms is None else dedup_ttl_ms
            avail = now + delay_ms
            self.seq += 1
            self.jobs[job_id] = {
                "payload": payload, "state": "queued", "attempts": 0, "token": 0,
                "deadline": 0, "available_at": avail, "dedup_ttl_ms": ttl, "ready_seq": self.seq,
            }
            heapq.heappush(self.ready, (avail, self.seq, job_id))
            return True

        def reschedule(self, job_id: str, now: int, delay_ms: int) -> bool:
            self._reclaim(now)
            job = self.jobs.get(job_id)
            if not job or job["state"] != "queued":
                return False
            job["available_at"] = now + delay_ms
            self.seq += 1
            job["ready_seq"] = self.seq
            heapq.heappush(self.ready, (job["available_at"], self.seq, job_id))
            return True

        def claim(self, now: int) -> tuple[str, object, int] | None:
            self._reclaim(now)
            if self.inflight >= self.max_inflight:
                return None
            while self.ready and self.ready[0][0] <= now:
                avail, seq, jid = heapq.heappop(self.ready)
                job = self.jobs.get(jid)
                if not job or job["state"] != "queued" or job["ready_seq"] != seq:
                    continue
                self.next_token += 1
                token = self.next_token
                job["state"], job["token"] = "leased", token
                job["attempts"] += 1
                job["deadline"] = now + self.lease_ms
                self.inflight += 1
                heapq.heappush(self.leases, (job["deadline"], token, jid))
                return (jid, job["payload"], token)
            return None

        def renew(self, job_id: str, token: int, now: int) -> bool:
            self._reclaim(now)
            job = self.jobs.get(job_id)
            if not job or job["state"] != "leased" or job["token"] != token:
                return False
            job["deadline"] = now + self.lease_ms
            heapq.heappush(self.leases, (job["deadline"], token, job_id))
            return True

        def ack(self, job_id: str, token: int, result: object, now: int) -> bool:
            self._reclaim(now)
            job = self.jobs.get(job_id)
            if not job or job["state"] != "leased" or job["token"] != token:
                return False
            del self.jobs[job_id]
            self.inflight -= 1
            exp = now + job["dedup_ttl_ms"]
            self.done[job_id] = (result, exp)
            heapq.heappush(self.done_exp, (exp, job_id))
            return True

        def nack(self, job_id: str, token: int, now: int, retry_delay_ms: int = 0) -> bool:
            self._reclaim(now)
            job = self.jobs.get(job_id)
            if not job or job["state"] != "leased" or job["token"] != token:
                return False
            self.inflight -= 1
            if job["attempts"] >= self.max_attempts:
                del self.jobs[job_id]
                self.dead_letters.append((job_id, job["payload"], now))
            else:
                job["state"], job["token"], job["available_at"] = "queued", 0, now + retry_delay_ms
                self.seq += 1
                job["ready_seq"] = self.seq
                heapq.heappush(self.ready, (job["available_at"], self.seq, job_id))
            return True

        def get_result(self, job_id: str, now: int) -> tuple[bool, object]:
            self._purge_done(now)
            entry = self.done.get(job_id)
            return (True, entry[0]) if entry else (False, None)

    # Test B1 fixed
    fq = FixedFencedLeaseQueue(lease_ms=100, max_attempts=2)
    fq.enqueue("j1", "p1", now=0)
    _, _, t1 = fq.claim(now=0)
    assert fq.renew("j1", t1, now=60) is True
    assert fq.claim(now=100) is None
    assert fq.claim(now=159) is None
    assert fq.ack("j1", t1, "ok", now=159) is True
    assert fq.inflight == 0
    # Test B2 fixed (both paths + FIFO tie-breaking!)
    fq = FixedFencedLeaseQueue(lease_ms=100, max_attempts=3)
    fq.enqueue("j1", "p1", now=0, delay_ms=100)
    assert fq.reschedule("j1", now=20, delay_ms=500) is True
    assert fq.claim(now=100) is None
    assert fq.claim(now=519) is None
    assert fq.claim(now=520)[0] == "j1"
    # FIFO tie-break check after advance + nack to same timestamp
    fq2 = FixedFencedLeaseQueue(lease_ms=100, max_attempts=3)
    fq2.enqueue("j1", "p1", now=0, delay_ms=100)
    fq2.reschedule("j1", now=10, delay_ms=10)  # avail=20
    _, _, tok = fq2.claim(now=20)
    fq2.enqueue("j2", "p2", now=25, delay_ms=75)  # avail=100, earlier queued!
    fq2.nack("j1", tok, now=30, retry_delay_ms=70)  # avail=100, later requeued!
    assert fq2.claim(now=100)[0] == "j2"
    assert fq2.claim(now=100)[0] == "j1"
    # Test B3 fixed
    fq = FixedFencedLeaseQueue(lease_ms=100, max_attempts=3)
    fq.enqueue("j_long", "L", now=0, dedup_ttl_ms=1000)
    fq.enqueue("j_short", "S", now=0, dedup_ttl_ms=50)
    _, _, tl = fq.claim(now=0)
    _, _, ts = fq.claim(now=0)
    fq.ack("j_long", tl, "resL", now=10)
    fq.ack("j_short", ts, None, now=20)  # falsy None!
    assert fq.get_result("j_short", now=69) == (True, None)  # D1 intact
    assert fq.get_result("j_short", now=70) == (False, None)
    assert fq.enqueue("j_short", "S2", now=70, dedup_ttl_ms=500) is True
    assert fq.get_result("j_long", now=100) == (True, "resL")
    # Test B4 fixed
    fq = FixedFencedLeaseQueue(lease_ms=100, max_attempts=1)
    fq.enqueue("j1", "p1", now=0)
    fq.claim(now=0)
    assert fq.enqueue("j1", "p2", now=120) is True
    assert len(fq.dead_letters) == 1
    fq2 = FixedFencedLeaseQueue(lease_ms=100, max_attempts=2)
    fq2.enqueue("j2", "p1", now=0)
    fq2.claim(now=0)
    assert fq2.reschedule("j2", now=120, delay_ms=500) is True
    assert fq2.claim(now=619) is None
    assert fq2.claim(now=620)[0] == "j2"
    # Test B5 fixed
    fq = FixedFencedLeaseQueue(lease_ms=100, max_attempts=3, max_inflight=1)
    fq.enqueue("j1", "p1", now=0)
    _, _, tok1 = fq.claim(now=0)
    assert fq.ack("j1", tok1, "stale", now=100) is False
    assert fq.inflight == 0
    _, _, tok2 = fq.claim(now=100)
    assert fq.nack("j1", tok2, now=120, retry_delay_ms=50) is True
    assert fq.ack("j1", tok2, "dup", now=130) is False
    assert fq.inflight == 0

    # Randomized invariant stress test (2,000 steps)
    rng = random.Random(20261206)
    fq = FixedFencedLeaseQueue(lease_ms=80, max_attempts=3, max_inflight=3, default_dedup_ttl_ms=150)
    now = 0
    known_tokens: list[tuple[str, int]] = []
    for _ in range(2000):
        now += rng.randint(0, 25)
        op = rng.choice(["enq", "resch", "claim", "renew", "ack", "nack", "get"])
        jid = f"job_{rng.randint(0, 7)}"
        if op == "enq":
            fq.enqueue(jid, rng.choice([None, 0, False, "", {"k": 1}]), now,
                       delay_ms=rng.randint(0, 60), dedup_ttl_ms=rng.choice([None, 30, 200]))
        elif op == "resch":
            fq.reschedule(jid, now, delay_ms=rng.randint(0, 60))
        elif op == "claim":
            res = fq.claim(now)
            if res is not None:
                known_tokens.append((res[0], res[2]))
        elif op in ("renew", "ack", "nack") and known_tokens:
            tj, tt = rng.choice(known_tokens)
            if op == "renew":
                fq.renew(tj, tt, now)
            elif op == "ack":
                fq.ack(tj, tt, rng.choice([None, 0, False, "", "ok"]), now)
            else:
                fq.nack(tj, tt, now, retry_delay_ms=rng.randint(0, 50))
        elif op == "get":
            fq.get_result(jid, now)
        leased_cnt = sum(1 for j in fq.jobs.values() if j["state"] == "leased")
        assert fq.inflight == leased_cnt, f"inflight drift: {fq.inflight} != {leased_cnt}"
        assert 0 <= fq.inflight <= fq.max_inflight
    print("  [PASS] FixedFencedLeaseQueue passed B1..B5, D1..D2, and 2,000-step invariant stress test!\n")


def verify_hard_logic_1(gt: dict) -> None:
    print("=== 3. Exact 4x16 Rational Simplex LP, SymPy Uniqueness Proof & 500k MC Verification of hard_logic_1 ===")
    pH, pL = Fraction(1, 2), Fraction(1, 2)
    gH, rH = Fraction(3, 4), Fraction(1, 4)
    gL, rL = Fraction(1, 4), Fraction(3, 4)
    aH, cHH, cHL = Fraction(3), Fraction(5), Fraction(-1)
    aL, cLH, cLL = Fraction(2), Fraction(9), Fraction(-1)

    # Method 1: Exact rational Simplex LP on full 4 x 16 normal-form zero-sum payoff matrix (zero assumptions!)
    A_strats = [(ah, al) for ah in (0, 1) for al in (0, 1)]  # 0=High, 1=Low
    B_strats = [(a, b, c, d) for a in (0, 1) for b in (0, 1) for c in (0, 1) for d in (0, 1)]  # (bHG,bHR,bLG,bLR)
    M = []
    for ah, al in A_strats:
        row = []
        for bHG, bHR, bLG, bLR in B_strats:
            uH = gH * (cHH if bHG else aH) + rH * (cHH if bHR else aH) if ah == 0 else gH * (cLH if bLG else aL) + rH * (cLH if bLR else aL)
            uL = gL * (cHL if bHG else aH) + rL * (cHL if bHR else aH) if al == 0 else gL * (cLL if bLG else aL) + rL * (cLL if bLR else aL)
            row.append(pH * uH + pL * uL)
        M.append(row)

    m, n = len(M), len(M[0])
    shift = max(Fraction(0), 1 - min(min(r) for r in M))
    Ap = [[M[i][j] + shift for j in range(n)] for i in range(m)]
    T = [Ap[i][:] + [Fraction(1 if k == i else 0) for k in range(m)] + [Fraction(1)] for i in range(m)]
    T.append([Fraction(-1)] * n + [Fraction(0)] * m + [Fraction(0)])
    basis = [n + i for i in range(m)]
    while True:
        enter = next((j for j in range(n + m) if T[m][j] < 0), -1)
        if enter == -1:
            break
        leave, best_r = -1, None
        for i in range(m):
            if T[i][enter] > 0:
                r = T[i][-1] / T[i][enter]
                if best_r is None or r < best_r or (r == best_r and basis[i] < basis[leave]):
                    best_r, leave = r, i
        assert leave != -1
        piv = T[leave][enter]
        T[leave] = [x / piv for x in T[leave]]
        for i in range(m + 1):
            if i != leave and T[i][enter] != 0:
                f = T[i][enter]
                T[i] = [T[i][k] - f * T[leave][k] for k in range(n + m + 1)]
        basis[leave] = enter

    z = [Fraction(0)] * n
    for i in range(m):
        if basis[i] < n:
            z[basis[i]] = T[i][-1]
    sum_z = T[m][-1]
    V_lp = Fraction(1) / sum_z - shift
    p_opt = [T[m][n + i] / sum_z for i in range(m)]
    q_opt = [zi / sum_z for zi in z]

    xH = sum(p_opt[idx] for idx, (ah, _) in enumerate(A_strats) if ah == 0)
    xL = sum(p_opt[idx] for idx, (_, al) in enumerate(A_strats) if al == 0)
    qHG = sum(q_opt[j] for j, s in enumerate(B_strats) if s[0] == 1)
    qHR = sum(q_opt[j] for j, s in enumerate(B_strats) if s[1] == 1)
    qLG = sum(q_opt[j] for j, s in enumerate(B_strats) if s[2] == 1)
    qLR = sum(q_opt[j] for j, s in enumerate(B_strats) if s[3] == 1)

    assert V_lp == Fraction(23, 13)
    assert (xH, xL) == (Fraction(4, 13), Fraction(6, 13))
    assert (qHG, qHR, qLG, qLR) == (Fraction(1, 13), Fraction(1), Fraction(0), Fraction(12, 13))

    # Verify full 4x16 saddle point against ALL pure strategies
    for i in range(m):
        assert sum(M[i][j] * q_opt[j] for j in range(n)) == V_lp
    tight_B = []
    for j in range(n):
        pay = sum(p_opt[i] * M[i][j] for i in range(m))
        assert pay >= V_lp
        if pay == V_lp:
            tight_B.append(B_strats[j])
    assert set(tight_B) == {(0, 1, 0, 0), (0, 1, 0, 1), (1, 1, 0, 0), (1, 1, 0, 1)}

    # Method 2: Independent SymPy strict uniqueness proof via complementary slackness
    sxH, sxL, sqHG, sqLR = sp.symbols("xH xL qHG qLR")
    eqs_A = []
    for bHG, bHR, bLG, bLR in tight_B:
        uHH = gH * (cHH if bHG else aH) + rH * (cHH if bHR else aH)
        uHL = gH * (cLH if bLG else aL) + rH * (cLH if bLR else aL)
        uLH = gL * (cHL if bHG else aH) + rL * (cHL if bHR else aH)
        uLL = gL * (cLL if bLG else aL) + rL * (cLL if bLR else aL)
        eqs_A.append(sp.Eq(pH * (sxH * uHH + (1 - sxH) * uHL) + pL * (sxL * uLH + (1 - sxL) * uLL), sp.Rational(23, 13)))
    assert sp.solve(eqs_A, [sxH, sxL]) == {sxH: sp.Rational(4, 13), sxL: sp.Rational(6, 13)}

    eqs_B = []
    for ah, al in A_strats:
        uH = (gH * (cHH * sqHG + aH * (1 - sqHG)) + rH * cHH) if ah == 0 else (gH * aL + rH * (cLH * sqLR + aL * (1 - sqLR)))
        uL = (gL * (cHL * sqHG + aH * (1 - sqHG)) + rL * cHL) if al == 0 else (gL * aL + rL * (cLL * sqLR + aL * (1 - sqLR)))
        eqs_B.append(sp.Eq(pH * uH + pL * uL, sp.Rational(23, 13)))
    assert sp.solve(eqs_B, [sqHG, sqLR]) == {sqHG: sp.Rational(1, 13), sqLR: sp.Rational(12, 13)}

    # Compute & check exact equilibrium observables and GT fields
    uH_star = gH * (cHH * qHG + aH * (1 - qHG)) + rH * cHH
    uL_star = gL * (cHL * qHG + aH * (1 - qHG)) + rL * cHL
    p_High = pH * xH + pL * xL
    p_H_given_High = (pH * xH) / p_High
    p_H_given_Low = (pH * (1 - xH)) / (1 - p_High)
    aud_HH = pH * xH * (gH * qHG + rH * qHR)
    aud_HL = pH * (1 - xH) * (gH * qLG + rH * qLR)
    aud_LH = pL * xL * (gL * qHG + rL * qHR)
    aud_LL = pL * (1 - xL) * (gL * qLG + rL * qLR)
    assert (aud_HH, aud_HL, aud_LH, aud_LL) == (Fraction(8, 169), Fraction(27, 338), Fraction(30, 169), Fraction(63, 338))
    p_audit = aud_HH + aud_HL + aud_LH + aud_LL
    p_H_given_audit = (aud_HH + aud_HL) / p_audit
    e_pay_given_audit = (aud_HH * cHH + aud_HL * cLH + aud_LH * cHL + aud_LL * cLL) / p_audit

    assert str(V_lp) == gt["V_star"] == "23/13"
    assert str(xH) == gt["A_strategy"]["x_H"] == "4/13"
    assert str(xL) == gt["A_strategy"]["x_L"] == "6/13"
    assert str(qHG) == gt["B_strategy"]["q_High_G"] == "1/13"
    assert str(qHR) == gt["B_strategy"]["q_High_R"] == "1"
    assert str(qLG) == gt["B_strategy"]["q_Low_G"] == "0"
    assert str(qLR) == gt["B_strategy"]["q_Low_R"] == "12/13"
    assert str(p_H_given_High) == gt["P_H_given_High"] == "2/5"
    assert str(e_pay_given_audit) == gt["E_payoff_given_Audit"] == "100/83"
    assert str(uH_star) == gt["intermediates"]["u_H_star"] == "47/13"
    assert str(uL_star) == gt["intermediates"]["u_L_star"] == "-1/13"
    assert str(p_High) == gt["intermediates"]["P_High"] == "5/13"
    assert str(p_H_given_Low) == gt["intermediates"]["P_H_given_Low"] == "9/16"
    assert str(p_audit) == gt["intermediates"]["P_Audit"] == "83/169"
    assert str(p_H_given_audit) == gt["intermediates"]["P_H_given_Audit"] == "43/166"

    # Verify documented trap values
    qH_ns, qL_ns = Fraction(5, 11), Fraction(3, 11)
    assert pH * (aH + (cHH - aH) * qH_ns) + pL * (aH + (cHL - aH) * qH_ns) == Fraction(28, 11)
    # Red-only trap check: qHG=0, qHR=1, qLG=0 => H indiff gives qLR=6/7, where L(High)=0 < L(Low)=1/14
    qLR_trap = Fraction(6, 7)
    assert gH * aH + rH * cHH == gH * aL + rH * (cLH * qLR_trap + aL * (1 - qLR_trap))
    assert gL * aH + rL * cHL == 0 and gL * aL + rL * (cLL * qLR_trap + aL * (1 - qLR_trap)) == Fraction(1, 14)

    # Method 3: Independent 500,000-trial Monte Carlo simulation
    rng = random.Random(20261206)
    trials = 500_000
    tot_pay = high_cnt = high_H_cnt = aud_cnt = aud_H_cnt = aud_pay = 0
    for _ in range(trials):
        is_H = rng.random() < 0.5
        is_G = rng.random() < (0.75 if is_H else 0.25)
        act_High = rng.random() < (float(xH) if is_H else float(xL))
        if act_High:
            high_cnt += 1
            if is_H:
                high_H_cnt += 1
            q = float(qHG) if is_G else float(qHR)
            audit = rng.random() < q
            pay = (5 if is_H else -1) if audit else 3
        else:
            q = float(qLG) if is_G else float(qLR)
            audit = rng.random() < q
            pay = (9 if is_H else -1) if audit else 2
        tot_pay += pay
        if audit:
            aud_cnt += 1
            if is_H:
                aud_H_cnt += 1
            aud_pay += pay

    mc_v = tot_pay / trials
    mc_ph_high = high_H_cnt / high_cnt
    mc_paud = aud_cnt / trials
    mc_epay_aud = aud_pay / aud_cnt
    assert abs(mc_v - float(V_lp)) < 0.015
    assert abs(mc_ph_high - float(p_H_given_High)) < 0.005
    assert abs(mc_paud - float(p_audit)) < 0.005
    assert abs(mc_epay_aud - float(e_pay_given_audit)) < 0.025
    print(f"  Exact 4x16 LP & SymPy Uniqueness: V*={V_lp}, A*=({xH}, {xL}), B*=({qHG}, {qHR}, {qLG}, {qLR})")
    print(f"  Observables: P(H|High)={p_H_given_High} ({float(p_H_given_High):.5f}), P(Audit)={p_audit}, E[Pay|Audit]={e_pay_given_audit} ({float(e_pay_given_audit):.5f})")
    print(f"  MC({trials} trials): V={mc_v:.5f}, P(H|High)={mc_ph_high:.5f}, P(Audit)={mc_paud:.5f}, E[Pay|Audit]={mc_epay_aud:.5f}")
    print("  [PASS] hard_logic_1 4x16 LP, strict uniqueness proof, traps, and 500k MC matched!\n")


def verify_hard_logic_2(gt: dict) -> None:
    print("=== 4. Exhaustive, GF(2), Proof-Lemma & Witness Verification of hard_logic_2 ===")

    def is_valid_grid(g: list[list[int]]) -> bool:
        n = len(g)
        if any(len(row) != n or any(x not in (0, 1) for x in row) for row in g):
            return False
        if any(sum(g[r]) % 2 == 0 for r in range(n)):
            return False
        if any(sum(g[r][c] for r in range(n)) % 2 == 0 for c in range(n)):
            return False
        for r in range(n - 1):
            for c in range(n - 1):
                if (g[r][c] + g[r + 1][c] + g[r][c + 1] + g[r + 1][c + 1]) % 2 == 0:
                    return False
        return True

    # 1. Exhaustive brute force over all 2^16 = 65,536 4x4 grids
    max4 = -1
    cnt4 = 0
    for bits in range(1 << 16):
        g = [[(bits >> (4 * r + c)) & 1 for c in range(4)] for r in range(4)]
        if is_valid_grid(g):
            k = bits.bit_count()
            if k > max4:
                max4 = k
                cnt4 = 1
            elif k == max4:
                cnt4 += 1
    assert max4 == gt["M_4"] == 10
    assert cnt4 == gt["count_M4"] == 16

    # 2. Verify explicit 4x4 example in ground_truth
    ex4 = gt["example_4x4"]
    assert is_valid_grid(ex4) and sum(sum(r) for r in ex4) == 10

    # 3. Verify GF(2) parameterization is 100% equivalent to 2x2-odd on n=4 (count = 2^(4+4-1) = 128)
    gf2_2x2_odd = 0
    bf_2x2_odd = 0
    for bits in range(1 << 16):
        g = [[(bits >> (4 * r + c)) & 1 for c in range(4)] for r in range(4)]
        if all((g[r][c] + g[r + 1][c] + g[r][c + 1] + g[r + 1][c + 1]) % 2 == 1 for r in range(3) for c in range(3)):
            bf_2x2_odd += 1
    for a_mask in range(1 << 3):
        a = [0] + [(a_mask >> i) & 1 for i in range(3)]
        for b_mask in range(1 << 4):
            b = [(b_mask >> j) & 1 for j in range(4)]
            g = [[a[r] ^ b[c] ^ ((r * c) & 1) for c in range(4)] for r in range(4)]
            assert all((g[r][c] + g[r + 1][c] + g[r][c + 1] + g[r + 1][c + 1]) % 2 == 1 for r in range(3) for c in range(3))
            gf2_2x2_odd += 1
    assert bf_2x2_odd == gf2_2x2_odd == 128

    # 4. Exact GF(2) enumeration for n=6 and n=8 + verify proof lemma for n=4, 8
    results = {}
    witness_8 = None
    for n in (4, 6, 8):
        best = -1
        cnt = 0
        target_naive = 3 * n * n // 4
        naive_row_odd_all_identical = True
        for a_mask in range(1 << (n - 1)):
            a = [0] + [(a_mask >> i) & 1 for i in range(n - 1)]
            for b_mask in range(1 << n):
                b = [(b_mask >> j) & 1 for j in range(n)]
                g = [[a[r] ^ b[c] ^ ((r * c) & 1) for c in range(n)] for r in range(n)]
                rows_ok = all(sum(g[r]) % 2 == 1 for r in range(n))
                if rows_ok and n in (4, 8):
                    k = sum(sum(row) for row in g)
                    assert k <= target_naive
                    if k == target_naive:
                        if not (all(g[r] == g[0] for r in range(0, n, 2)) and all(g[r] == g[1] for r in range(1, n, 2))):
                            naive_row_odd_all_identical = False
                if rows_ok and all(sum(g[r][c] for r in range(n)) % 2 == 1 for c in range(n)):
                    k = sum(sum(row) for row in g)
                    if k > best:
                        best = k
                        cnt = 1
                        if n == 8:
                            witness_8 = g
                    elif k == best:
                        cnt += 1
        assert naive_row_odd_all_identical is True
        results[n] = (best, cnt)

    assert results[4] == (10, 16)
    assert results[6] == (-1, 0) and gt["n_6_exists"] is False
    assert results[8] == (46, 64) and gt["M_8"] == 46 and gt["count_M8"] == 64
    assert witness_8 is not None and is_valid_grid(witness_8) and sum(sum(r) for r in witness_8) == 46

    # 5. Random Monte Carlo sampling over GF(2) grids (50,000 samples for n=6, 8)
    rng = random.Random(20261206)
    for n, bound in ((6, -1), (8, 46)):
        mc_max = -1
        for _ in range(50_000):
            a = [rng.randint(0, 1) for _ in range(n)]
            b = [rng.randint(0, 1) for _ in range(n)]
            g = [[a[r] ^ b[c] ^ ((r * c) & 1) for c in range(n)] for r in range(n)]
            if is_valid_grid(g):
                mc_max = max(mc_max, sum(sum(r) for r in g))
        assert mc_max <= bound, f"MC exceeded bound for n={n}: {mc_max} > {bound}"
        if n == 8:
            assert mc_max == 46

    print(f"  n=4 (brute force 2^16): M(4)={max4}, count={cnt4}, explicit witness valid (sum=10)")
    print(f"  n=6 (exact GF(2)): valid_count=0 (IMPOSSIBLE)")
    print(f"  n=8 (exact GF(2) + 50k MC): M(8)=46, count=64, explicit 8x8 witness valid (sum=46)")
    print("  Proof lemma verified: all 2x2-odd + row-odd grids reaching 12 (n=4) / 48 (n=8) have identical even/odd rows -> even col sums!")
    print("  [PASS] hard_logic_2 exhaustive, GF(2), witness, proof-lemma & MC verified!\n")


def verify_hard_zh_1(task: dict) -> None:
    print("=== 5. Exact Numeric Ledger & Wording Verification of hard_zh_1 ===")
    gt = task["ground_truth"]
    led = gt["numeric_ledger"]

    # N1: SLA 99.99% vs RTO 12 min & planned maintenance 360 min/month
    month_min = 30 * 24 * 60
    assert month_min == led["month_minutes"] == 43200
    allowed_9999 = Fraction(month_min) * (1 - Fraction(9999, 10000))
    assert allowed_9999 == Fraction(432, 100) and f"{float(allowed_9999):.2f}" == led["sla_9999_allowed_downtime_min"] == "4.32"
    rto_ratio = Fraction(12) / allowed_9999
    assert f"{rto_ratio.numerator}/{rto_ratio.denominator}" == led["rto_over_sla_ratio"] == "25/9"
    maint_min = 2 * 3 * 60
    assert maint_min == led["planned_maint_min_per_month"] == 360
    maint_ratio = Fraction(maint_min) / allowed_9999
    assert f"{maint_ratio.numerator}/{maint_ratio.denominator}" == led["planned_maint_over_sla_ratio"] == "250/3"
    real_avail = Fraction(month_min - maint_min, month_min)
    assert real_avail == Fraction(119, 120) and f"{float(real_avail) * 100:.4f}%" == led["real_avail_after_planned_maint_pct"]

    # N2: Little's Law (4x25=100 conns, DB max_connections=120, 4000 TPS, 50ms)
    app_pool = 4 * 25
    assert app_pool == led["app_pool_total"] == 100
    assert app_pool + 20 == led["db_max_connections"] == 120
    req_conns = Fraction(4000) * Fraction(50, 1000)
    max_tps = Fraction(app_pool) / Fraction(50, 1000)
    assert req_conns == led["required_concurrent_conns"] == 200
    assert max_tps == led["max_achievable_tps_with_100_conns"] == 2000

    # N3: Billing explosion (quoted 58,000 vs actual 93,000, +35,000 / +60.34%)
    base_compute = 30000
    quoted_storage = 20 * 1000 * Fraction(50, 100)  # 10,000
    quoted_egress = 10 * 1000 * Fraction(80, 100)   # 8,000
    security_suite = 10000
    quoted_total = base_compute + quoted_storage + quoted_egress + security_suite
    assert quoted_total == led["quoted_monthly_rmb"] == 58000

    actual_storage = 20 * 3 * 1000 * Fraction(50, 100)  # 30,000
    actual_cross_az = 30 * 1000 * Fraction(50, 100)     # 15,000
    actual_total = base_compute + actual_storage + quoted_egress + actual_cross_az + security_suite
    delta = actual_total - quoted_total
    delta_pct = float(delta / quoted_total) * 100
    assert actual_storage == led["actual_storage_rmb"] == 30000
    assert actual_storage - quoted_storage == led["storage_delta_rmb"] == 20000
    assert actual_cross_az == led["actual_cross_az_sync_rmb"] == 15000
    assert actual_total == led["actual_monthly_rmb"] == 93000
    assert delta == led["total_delta_rmb"] == 35000
    assert f"{delta_pct:.2f}%" == led["total_delta_pct"] == "60.34%"

    # W1: 99.9% exact boundary = 43.2 min; 15 min threshold > 4.32 min
    downtime_999 = Fraction(month_min) * (1 - Fraction(999, 1000))
    assert downtime_999 == Fraction(432, 10) and f"{float(downtime_999):.1f}" == led["sla_999_downtime_min"] == "43.2"

    # Wording hygiene check: ensure decoys (5.3 & 5.5) do NOT use "以上/以下/以内" (immune to 4.4 exclusive-bound rule)
    m_doc = re.search(r"---\n(.*?)\n---", task["prompt"], flags=re.S)
    doc = m_doc.group(1)
    for clause_pat, name in ((r"3\.\s*\*\*审计日志\*\*.*", "Decoy D1 (5.3)"), (r"5\.\s*\*\*不可抗力与封顶\*\*.*", "Decoy D2 (5.5)")):
        mc = re.search(clause_pat, doc)
        assert mc is not None, f"Could not locate {name}"
        clause_txt = mc.group(0)
        for amb in ("以上", "以下", "以内"):
            assert amb not in clause_txt, f"Decoy {name} accidentally uses '{amb}'!"

    print(f"  N1: 99.99% allowed = {float(allowed_9999):.2f} min/mo vs RTO=12 min ({rto_ratio}x) & maint=360 min ({maint_ratio}x, real avail {float(real_avail)*100:.2f}%)")
    print(f"  N2: 4,000 TPS * 50ms = {req_conns} conns > app pool {app_pool} (max {max_tps} TPS) & DB max_conns 120")
    print(f"  N3: Quoted ¥{int(quoted_total):,} vs Actual ¥{int(actual_total):,} (+¥{int(delta):,} / +{delta_pct:.2f}%: storage +¥20k, cross-AZ +¥15k)")
    print(f"  W1/W2/W3 + D1/D2 wording hygiene: 99.9% exact={float(downtime_999):.1f} min gap; decoys strictly immune to exclusive-bound rule")
    print("  [PASS] hard_zh_1 numeric ledger & wording hygiene verified!\n")


def main() -> int:
    tasks = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
    by_id = check_schema_and_hygiene(tasks)
    verify_hard_code_1(extract_fenced_code(by_id["hard_code_1"]["prompt"], "python"))
    verify_hard_logic_1(by_id["hard_logic_1"]["ground_truth"])
    verify_hard_logic_2(by_id["hard_logic_2"]["ground_truth"])
    verify_hard_zh_1(by_id["hard_zh_1"])
    print("ALL PHASE-2 BENCHMARK GROUND TRUTH CHECKS PASSED 100%!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
