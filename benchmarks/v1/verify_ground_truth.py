#!/usr/bin/env python3
"""
Empirical & mathematical Ground Truth verification script for MiniMax-M4 CoT Language Benchmark.
Reads tasks.json directly, validates schema/hygiene/line counts, executes code_1 (Node.js)
and code_2 (Python sqlite3) to reproduce every listed bug and verify minimal fixes,
and strictly verifies logic_1 & logic_2 via exact enumeration/DP + simulation.
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
import subprocess
import sys
from fractions import Fraction
from functools import lru_cache
from itertools import permutations
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
TASKS_PATH = BENCH_DIR / "tasks.json"


def extract_fenced_code(prompt: str, lang: str) -> str:
    pattern = rf"```{re.escape(lang)}\n(.*?)\n```"
    m = re.search(pattern, prompt, flags=re.S)
    assert m is not None, f"Could not find ```{lang} block in prompt"
    return m.group(1)


def check_schema_and_hygiene(tasks: list[dict]) -> dict[str, dict]:
    print("=== 1. Schema, Line-Count & Contamination Hygiene Check ===")
    assert len(tasks) == 6, f"Expected 6 tasks, got {len(tasks)}"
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
        for req_key in ("id", "track", "title", "prompt", "ground_truth", "key_points"):
            assert req_key in t, f"Task missing key {req_key}: {t}"
        assert t["id"] not in by_id, f"Duplicate task id: {t['id']}"
        by_id[t["id"]] = t
        tracks[t["track"]] += 1
        prompt_lower = t["prompt"].lower()
        for bad in forbidden_terms:
            assert bad not in prompt_lower, f"Contamination term '{bad}' found in {t['id']} prompt!"

    assert tracks == {"code": 2, "logic": 2, "zh": 2}, f"Track counts mismatch: {tracks}"

    code1_src = extract_fenced_code(by_id["code_1"]["prompt"], "js")
    code2_src = extract_fenced_code(by_id["code_2"]["prompt"], "python")
    n1 = len(code1_src.splitlines())
    n2 = len(code2_src.splitlines())
    print(f"  code_1 line count = {n1} (required 30..60)")
    print(f"  code_2 line count = {n2} (required 30..60)")
    assert 30 <= n1 <= 60, f"code_1 line count {n1} outside 30..60"
    assert 30 <= n2 <= 60, f"code_2 line count {n2} outside 30..60"
    assert f"共 {n1} 行" in by_id["code_1"]["prompt"], f"code_1 prompt line count mismatch (actual {n1})"
    assert f"共 {n2} 行" in by_id["code_2"]["prompt"], f"code_2 prompt line count mismatch (actual {n2})"
    print("  [PASS] Schema, exact line counts, and zero-contamination checks passed.\n")
    return by_id


def verify_code_1(code1_src: str) -> None:
    print("=== 2. Empirical Verification of code_1 (Node.js SingleFlightCache) ===")
    js_harness = code1_src + r"""

const assert = require("node:assert/strict");

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function runBugRepros() {
  const results = {};

  // --- Repro B1: invalidate(key) vs in-flight coalescing & stale cache write-back ---
  {
    const c = new SingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    let calls = 0;
    let resolveFirst;
    const loader1 = () => {
      calls += 1;
      return new Promise((r) => { resolveFirst = r; });
    };
    const pA = c.getOrLoad("k1", loader1);
    await sleep(5);
    c.invalidate("k1");
    // B arrives after invalidate; bug causes B to coalesce onto stale flight A
    const pB = c.getOrLoad("k1", async () => { calls += 1; return "v2_fresh"; });
    resolveFirst("v1_stale");
    const [valA, valB] = await Promise.all([pA, pB]);
    const valAfter = c.get("k1");
    assert.equal(calls, 1, "B1 repro expects B coalesced onto A");
    assert.equal(valA, "v1_stale");
    assert.equal(valB, "v1_stale", "B1 repro: post-invalidate caller got stale value");
    assert.equal(valAfter, "v1_stale", "B1 repro: stale value poisoned cache after invalidate");
    results.B1 = "REPRODUCED (post-invalidate caller coalesced onto stale v1 AND cache poisoned with v1_stale)";
  }

  // --- Repro B2: zombie aborted flight remains in inflight and kills next caller ---
  {
    const c = new SingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    const acA = new AbortController();
    let loaderCalls = 0;
    const slowAbortLoader = (sig) => {
      loaderCalls += 1;
      return new Promise((resolve, reject) => {
        sig.addEventListener("abort", () => {
          // Simulates async cleanup / fetch abort taking 30ms before rejecting
          setTimeout(() => reject(new Error("loader_aborted")), 30);
        });
      });
    };
    const pA = c.getOrLoad("k2", slowAbortLoader, { signal: acA.signal });
    await sleep(5);
    acA.abort(new Error("callerA_cancelled"));
    await assert.rejects(pA, /callerA_cancelled/);
    // Before slowAbortLoader settles (30ms window), Caller B arrives with NO abort
    const pB = c.getOrLoad("k2", async () => { loaderCalls += 1; return "fresh_for_B"; });
    let bErr = null;
    try {
      await pB;
    } catch (e) {
      bErr = e;
    }
    assert.equal(loaderCalls, 1, "B2 repro expects B attached to dying flight");
    assert.ok(bErr && /loader_aborted/.test(bErr.message), "B2 repro: healthy caller B failed with A's abort!");
    results.B2 = "REPRODUCED (caller B joined dying aborted flight and failed with loader_aborted)";
  }

  // --- Repro B3: pre-aborted signal triggers loader AND causes UnhandledPromiseRejection ---
  {
    const c = new SingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    const unhandled = [];
    const onUnhandled = (err) => { unhandled.push(err); };
    process.on("unhandledRejection", onUnhandled);

    let loaderInvoked = false;
    const preAborted = AbortSignal.abort(new Error("already_aborted"));
    const p = c.getOrLoad("k3", (sig) => {
      loaderInvoked = true;
      return new Promise((_, reject) => {
        if (sig.aborted) reject(new Error("loader_saw_abort"));
      });
    }, { signal: preAborted });

    await assert.rejects(p, /already_aborted/);
    await sleep(25);
    process.off("unhandledRejection", onUnhandled);
    assert.equal(loaderInvoked, true, "B3 repro: loader was needlessly invoked for pre-aborted signal");
    assert.equal(unhandled.length, 1, "B3 repro: flight.promise triggered UnhandledPromiseRejection!");
    assert.match(unhandled[0].message, /loader_saw_abort/);
    results.B3 = "REPRODUCED (loader needlessly invoked + UnhandledPromiseRejection emitted)";
  }

  // --- Repro B4: cancelWaiter double-decrement with signal + timeoutMs kills healthy sibling waiter ---
  {
    const c = new SingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    const acA = new AbortController();
    let loaderAborted = false;
    const loader = (sig) => new Promise((resolve, reject) => {
      const t = setTimeout(() => resolve("ok_value"), 120);
      sig.addEventListener("abort", () => {
        loaderAborted = true;
        clearTimeout(t);
        reject(new Error("shared_loader_aborted"));
      });
    });

    // Caller A passes BOTH signal and timeoutMs; Caller B is a healthy waiter with neither
    const pA = c.getOrLoad("k4", loader, { signal: acA.signal, timeoutMs: 40 });
    const pB = c.getOrLoad("k4", loader);
    await sleep(10);
    // A cancels via signal at t=10ms -> waiters drops 2 -> 1 (timer 40ms NOT cleared!)
    acA.abort(new Error("A_abort"));
    await assert.rejects(pA, /A_abort/);
    // At t=40ms, A's leaked timer fires cancelWaiter AGAIN -> waiters drops 1 -> 0 -> ABORTS loader -> KILLS B!
    let bErr = null;
    try {
      await pB;
    } catch (e) {
      bErr = e;
    }
    assert.equal(loaderAborted, true, "B4 repro: shared loader was wrongly aborted");
    assert.ok(bErr && /shared_loader_aborted/.test(bErr.message), "B4 repro: healthy Caller B killed by Caller A's double decrement!");
    results.B4 = "REPRODUCED (Caller A double-decremented waiters 2->1->0 and killed healthy Caller B)";
  }

  return results;
}

class FixedSingleFlightCache {
  constructor({ ttlMs = 5000, maxEntries = 100 } = {}) {
    this.ttlMs = ttlMs;
    this.maxEntries = maxEntries;
    this.cache = new Map();
    this.inflight = new Map();
  }
  get(key) {
    const entry = this.cache.get(key);
    if (!entry) return undefined;
    if (Date.now() >= entry.expiresAt) { this.cache.delete(key); return undefined; }
    this.cache.delete(key);
    this.cache.set(key, entry);
    return entry.value;
  }
  invalidate(key) {
    this.cache.delete(key);
    const flight = this.inflight.get(key);
    if (flight) {
      flight.invalidated = true;
      this.inflight.delete(key);
    }
  }
  async getOrLoad(key, loader, { signal, timeoutMs } = {}) {
    const cached = this.get(key);
    if (cached !== undefined) return cached;
    if (signal?.aborted) throw (signal.reason ?? new Error("Aborted"));

    let flight = this.inflight.get(key);
    if (!flight) {
      const abortCtrl = new AbortController();
      const newFlight = { promise: null, abortCtrl, waiters: 0, invalidated: false };
      const promise = Promise.resolve()
        .then(() => loader(abortCtrl.signal))
        .then((v) => {
          if (!newFlight.invalidated && !abortCtrl.signal.aborted) this._set(key, v);
          return v;
        })
        .finally(() => {
          if (this.inflight.get(key) === newFlight) this.inflight.delete(key);
        });
      promise.catch(() => {});
      newFlight.promise = promise;
      flight = newFlight;
      this.inflight.set(key, flight);
    }

    flight.waiters += 1;
    return new Promise((resolve, reject) => {
      let timer = null;
      let settled = false;
      const cleanup = () => {
        clearTimeout(timer);
        if (signal) signal.removeEventListener("abort", onAbort);
      };
      const cancelWaiter = (err) => {
        if (settled) return;
        settled = true;
        cleanup();
        flight.waiters -= 1;
        if (flight.waiters === 0) {
          if (this.inflight.get(key) === flight) this.inflight.delete(key);
          flight.abortCtrl.abort();
        }
        reject(err);
      };
      const onAbort = () => cancelWaiter(signal.reason ?? new Error("Aborted"));
      if (signal) signal.addEventListener("abort", onAbort, { once: true });
      if (timeoutMs > 0) timer = setTimeout(() => cancelWaiter(new Error("Timeout")), timeoutMs);

      flight.promise.then(
        (v) => { if (settled) return; settled = true; cleanup(); resolve(v); },
        (e) => { if (settled) return; settled = true; cleanup(); reject(e); }
      );
    });
  }
  _set(key, value) {
    if (this.cache.has(key)) this.cache.delete(key);
    else if (this.cache.size >= this.maxEntries) this.cache.delete(this.cache.keys().next().value);
    this.cache.set(key, { value, expiresAt: Date.now() + this.ttlMs });
  }
}

async function runFixedChecks() {
  const unhandled = [];
  const onUnhandled = (err) => unhandled.push(err);
  process.on("unhandledRejection", onUnhandled);

  // Check B1 fixed
  {
    const c = new FixedSingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    let resolveFirst;
    const pA = c.getOrLoad("k1", () => new Promise((r) => { resolveFirst = r; }));
    await sleep(5);
    c.invalidate("k1");
    const pB = c.getOrLoad("k1", async () => { await sleep(30); return "v2_fresh"; });
    resolveFirst("v1_stale");
    assert.equal(await pA, "v1_stale");
    assert.equal(c.get("k1"), undefined, "B1 fix: stale v1 must NOT poison cache");
    assert.equal(await pB, "v2_fresh");
    assert.equal(c.get("k1"), "v2_fresh");
  }
  // Check B2 fixed
  {
    const c = new FixedSingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    const acA = new AbortController();
    const slowAbortLoader = (sig) => new Promise((_, reject) => {
      sig.addEventListener("abort", () => setTimeout(() => reject(new Error("loader_aborted")), 30));
    });
    const pA = c.getOrLoad("k2", slowAbortLoader, { signal: acA.signal });
    await sleep(5);
    acA.abort(new Error("A_abort"));
    await assert.rejects(pA, /A_abort/);
    const pB = c.getOrLoad("k2", async () => { await sleep(40); return "fresh_for_B"; });
    assert.equal(await pB, "fresh_for_B");
  }
  // Check B3 fixed
  {
    const c = new FixedSingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    let invoked = false;
    await assert.rejects(
      c.getOrLoad("k3", async () => { invoked = true; return "x"; }, { signal: AbortSignal.abort(new Error("pre")) }),
      /pre/
    );
    assert.equal(invoked, false);
  }
  // Check B4 fixed (both abort-first and timeout-first directions)
  {
    const c = new FixedSingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    const acA = new AbortController();
    const loader = (sig) => new Promise((resolve, reject) => {
      const t = setTimeout(() => resolve("ok_value"), 90);
      sig.addEventListener("abort", () => { clearTimeout(t); reject(new Error("aborted")); });
    });
    const pA = c.getOrLoad("k4", loader, { signal: acA.signal, timeoutMs: 35 });
    const pB = c.getOrLoad("k4", loader);
    await sleep(10);
    acA.abort(new Error("A_abort"));
    await assert.rejects(pA, /A_abort/);
    assert.equal(await pB, "ok_value");
  }
  {
    const c = new FixedSingleFlightCache({ ttlMs: 5000, maxEntries: 10 });
    const acA = new AbortController();
    const loader = (sig) => new Promise((resolve, reject) => {
      const t = setTimeout(() => resolve("ok_value_2"), 90);
      sig.addEventListener("abort", () => { clearTimeout(t); reject(new Error("aborted")); });
    });
    const pA = c.getOrLoad("k4b", loader, { signal: acA.signal, timeoutMs: 20 });
    const pB = c.getOrLoad("k4b", loader);
    await assert.rejects(pA, /Timeout/);
    acA.abort(new Error("late_abort"));
    assert.equal(await pB, "ok_value_2");
  }
  await sleep(30);
  process.off("unhandledRejection", onUnhandled);
  assert.equal(unhandled.length, 0, "FixedSingleFlightCache must have 0 unhandled rejections");
}

(async () => {
  const repro = await runBugRepros();
  await runFixedChecks();
  console.log(JSON.stringify({ repro, fixed: "ALL_PASS" }, null, 2));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", js_harness],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        print("STDOUT:", proc.stdout)
        print("STDERR:", proc.stderr)
        raise AssertionError(f"Node.js verification for code_1 failed with exit {proc.returncode}")
    out = json.loads(proc.stdout)
    for k, v in out["repro"].items():
        print(f"  [{k}] {v}")
    print(f"  [PASS] FixedSingleFlightCache: {out['fixed']}\n")


def verify_code_2(code2_src: str) -> None:
    print("=== 3. Empirical Verification of code_2 (Python sqlite3 LedgerService) ===")
    ns: dict = {}
    exec(code2_src, ns)
    LedgerService = ns["LedgerService"]

    # --- Repro B1: insufficient balance commits ghost transfer & blocks retry ---
    conn = sqlite3.connect(":memory:")
    svc = LedgerService(conn)
    conn.execute("INSERT INTO accounts VALUES ('alice', 50), ('bob', 0)")
    conn.commit()
    ok = svc.transfer("tx_ghost", "alice", "bob", 100, 1000)
    assert ok is False
    ghost_rows = conn.execute("SELECT tx_id FROM transfers WHERE tx_id='tx_ghost'").fetchall()
    assert len(ghost_rows) == 1, "B1 repro: ghost transfer was committed despite returning False!"
    # Top up alice and retry same tx_id -> blocked forever by ghost row!
    conn.execute("UPDATE accounts SET balance_cents = 200 WHERE user_id='alice'")
    conn.commit()
    retry_ok = svc.transfer("tx_ghost", "alice", "bob", 100, 1001)
    assert retry_ok is False, "B1 repro: legitimate retry blocked by ghost tx_id!"
    print("  [B1] REPRODUCED (ghost transfer committed on return False + permanently blocks retry)")

    # --- Repro B2: missing to_user deducts from_user and destroys money ---
    conn = sqlite3.connect(":memory:")
    svc = LedgerService(conn)
    conn.execute("INSERT INTO accounts VALUES ('alice', 500)")
    conn.commit()
    ok = svc.transfer("tx_vanish", "alice", "nonexistent_bob", 200, 1000)
    assert ok is True, "B2 repro: transfer returned True for missing to_user"
    total_bal = conn.execute("SELECT SUM(balance_cents) FROM accounts").fetchone()[0]
    assert total_bal == 300, f"B2 repro: 200 cents vanished! total_bal={total_bal}"
    print("  [B2] REPRODUCED (from_user debited 200 cents, missing to_user silently ignored, total_bal dropped 500->300)")

    # --- Repro B3: iter_transfers silently drops same-timestamp rows across page boundary ---
    conn = sqlite3.connect(":memory:")
    svc = LedgerService(conn)
    conn.execute("INSERT INTO accounts VALUES ('alice', 1000), ('bob', 0)")
    conn.commit()
    for tx in ("tx1", "tx2", "tx3"):
        assert svc.transfer(tx, "alice", "bob", 10, 1000) is True
    assert svc.transfer("tx4", "alice", "bob", 10, 1001) is True
    got = [r[0] for r in svc.iter_transfers(1000, page_size=2)]
    assert got == ["tx1", "tx2", "tx4"], f"B3 repro expected tx3 dropped, got {got}"
    print(f"  [B3] REPRODUCED (iter_transfers page_size=2 returned {got}, silently skipping tx3 at t=1000)")

    # --- Repro B4: net_flow_since dual LEFT JOIN Cartesian fan-out ---
    conn = sqlite3.connect(":memory:")
    svc = LedgerService(conn)
    conn.execute("INSERT INTO accounts VALUES ('alice', 1000), ('bob', 1000)")
    conn.commit()
    # 2 incoming transfers to alice: +100, +200 (true inflow = 300)
    svc.transfer("in1", "bob", "alice", 100, 2000)
    svc.transfer("in2", "bob", "alice", 200, 2001)
    # 3 outgoing transfers from alice: -50, -50, -50 (true outflow = 150)
    svc.transfer("out1", "alice", "bob", 50, 2002)
    svc.transfer("out2", "alice", "bob", 50, 2003)
    svc.transfer("out3", "alice", "bob", 50, 2004)
    # True net flow = 300 - 150 = +150; buggy query computes 3*300 - 2*150 = +600!
    buggy_net = svc.net_flow_since("alice", 2000)
    assert buggy_net == 600, f"B4 repro expected 600 (3*300 - 2*150), got {buggy_net}"
    print(f"  [B4] REPRODUCED (net_flow_since returned {buggy_net} instead of true net flow 150 due to 2x3 JOIN fan-out)")

    # --- Verify minimal fixed LedgerService passes all 4 tests ---
    class FixedLedgerService(LedgerService):
        def transfer(self, tx_id: str, from_user: str, to_user: str, amount_cents: int, now_ts: int) -> bool:
            if amount_cents <= 0 or from_user == to_user:
                raise ValueError("invalid transfer")
            with self.conn:
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO transfers(tx_id, from_user, to_user, amount_cents, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (tx_id, from_user, to_user, amount_cents, now_ts),
                )
                if cur.rowcount == 0:
                    return False
                cur = self.conn.execute(
                    "UPDATE accounts SET balance_cents = balance_cents - ? "
                    "WHERE user_id = ? AND balance_cents >= ?",
                    (amount_cents, from_user, amount_cents),
                )
                if cur.rowcount == 0:
                    self.conn.rollback()
                    return False
                cur = self.conn.execute(
                    "UPDATE accounts SET balance_cents = balance_cents + ? WHERE user_id = ?",
                    (amount_cents, to_user),
                )
                if cur.rowcount == 0:
                    self.conn.rollback()
                    return False
                return True

        def iter_transfers(self, start_ts: int, page_size: int = 50):
            last_ts = None
            last_tx = None
            while True:
                if last_ts is None:
                    rows = self.conn.execute(
                        "SELECT tx_id, from_user, to_user, amount_cents, created_at "
                        "FROM transfers WHERE created_at >= ? ORDER BY created_at ASC, tx_id ASC LIMIT ?",
                        (start_ts, page_size),
                    ).fetchall()
                else:
                    rows = self.conn.execute(
                        "SELECT tx_id, from_user, to_user, amount_cents, created_at "
                        "FROM transfers WHERE (created_at, tx_id) > (?, ?) "
                        "ORDER BY created_at ASC, tx_id ASC LIMIT ?",
                        (last_ts, last_tx, page_size),
                    ).fetchall()
                if not rows:
                    break
                yield from rows
                if len(rows) < page_size:
                    break
                last_tx = rows[-1][0]
                last_ts = rows[-1][4]

        def net_flow_since(self, user_id: str, since_ts: int) -> int:
            row = self.conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN to_user = ? THEN amount_cents ELSE 0 END), 0) - "
                "       COALESCE(SUM(CASE WHEN from_user = ? THEN amount_cents ELSE 0 END), 0) "
                "FROM transfers WHERE created_at >= ? AND (to_user = ? OR from_user = ?)",
                (user_id, user_id, since_ts, user_id, user_id),
            ).fetchone()
            return row[0] if row else 0

    conn = sqlite3.connect(":memory:")
    fsvc = FixedLedgerService(conn)
    conn.execute("INSERT INTO accounts VALUES ('alice', 50), ('bob', 1000)")
    conn.commit()
    # B1 fixed
    assert fsvc.transfer("tx1", "alice", "bob", 100, 1000) is False
    assert conn.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 0
    conn.execute("UPDATE accounts SET balance_cents = 500 WHERE user_id='alice'")
    conn.commit()
    assert fsvc.transfer("tx1", "alice", "bob", 100, 1000) is True
    assert fsvc.transfer("tx1", "alice", "bob", 100, 1000) is False  # idempotency
    # B2 fixed
    assert fsvc.transfer("tx2", "alice", "ghost", 50, 1000) is False
    assert conn.execute("SELECT balance_cents FROM accounts WHERE user_id='alice'").fetchone()[0] == 400
    assert conn.execute("SELECT COUNT(*) FROM transfers WHERE tx_id='tx2'").fetchone()[0] == 0
    # B3 fixed
    assert fsvc.transfer("tx3", "alice", "bob", 50, 1000) is True
    assert fsvc.transfer("tx4", "alice", "bob", 50, 1000) is True
    assert fsvc.transfer("tx5", "bob", "alice", 200, 1001) is True
    assert fsvc.transfer("tx6", "bob", "alice", 100, 1001) is True
    all_tx = [r[0] for r in fsvc.iter_transfers(1000, page_size=2)]
    assert all_tx == ["tx1", "tx3", "tx4", "tx5", "tx6"]
    # B4 fixed: alice outflow = 100+50+50 = 200 (3 txs), inflow = 200+100 = 300 (2 txs) => net = +100
    assert fsvc.net_flow_since("alice", 1000) == 100
    assert fsvc.net_flow_since("bob", 1000) == -100
    print("  [PASS] FixedLedgerService passed all B1..B4 and regression checks.\n")


def verify_logic_1(gt: dict) -> None:
    print("=== 4. Exact & Monte Carlo Verification of logic_1 ===")
    pool = ["GG", "GD1", "GD2", "DD"]
    bad_cnt = {"GG": 0, "GD1": 1, "GD2": 1, "DD": 2}
    good_cnt = {"GG": 2, "GD1": 1, "GD2": 1, "DD": 0}

    perms = list(permutations(pool))
    prior = Fraction(1, len(perms))
    p_box2 = Fraction(0)
    p1_num = Fraction(0)
    p2_num = Fraction(0)
    p3_num = Fraction(0)

    for b1, b2, b3, b4 in perms:
        total_bad_234 = bad_cnt[b2] + bad_cnt[b3] + bad_cnt[b4]
        assert total_bad_234 in (2, 3, 4)
        prob_pick_b2 = Fraction(bad_cnt[b2], total_bad_234)
        joint = prior * prob_pick_b2
        p_box2 += joint
        p1_num += joint * Fraction(good_cnt[b1], 2)
        if bad_cnt[b2] > 0:
            p2_num += joint * Fraction(good_cnt[b2], 1)
        p3_num += joint * Fraction(good_cnt[b3], 2)

    p1 = p1_num / p_box2
    p2 = p2_num / p_box2
    p3 = p3_num / p_box2

    assert p_box2 == Fraction(1, 3)
    assert f"{p1.numerator}/{p1.denominator}" == gt["P1"] == "1/2"
    assert f"{p2.numerator}/{p2.denominator}" == gt["P2"] == "13/24"
    assert f"{p3.numerator}/{p3.denominator}" == gt["P3"] == "59/96"
    assert p3 > p2 > p1

    # Independent Monte Carlo verification (300,000 trials)
    rng = random.Random(20261206)
    chips_map = {"GG": ["G", "G"], "GD1": ["G", "D"], "GD2": ["G", "D"], "DD": ["D", "D"]}
    hits = 0
    g1 = g2 = g3 = 0
    for _ in range(300_000):
        boxes = pool[:]
        rng.shuffle(boxes)
        # Collect all bad chip coordinates (box_idx, chip_idx) in boxes 1, 2, 3 (0-indexed for Box 2,3,4)
        bad_pool = []
        for idx in (1, 2, 3):
            for ci, ch in enumerate(chips_map[boxes[idx]]):
                if ch == "D":
                    bad_pool.append((idx, ci))
        chosen_box, chosen_ci = rng.choice(bad_pool)
        if chosen_box != 1:  # Observe Box 2 (index 1)
            continue
        hits += 1
        if rng.choice(chips_map[boxes[0]]) == "G":
            g1 += 1
        rem_ci = 1 - chosen_ci
        if chips_map[boxes[1]][rem_ci] == "G":
            g2 += 1
        if rng.choice(chips_map[boxes[2]]) == "G":
            g3 += 1

    mc_p1, mc_p2, mc_p3 = g1 / hits, g2 / hits, g3 / hits
    assert abs(mc_p1 - float(p1)) < 0.005
    assert abs(mc_p2 - float(p2)) < 0.005
    assert abs(mc_p3 - float(p3)) < 0.005
    print(f"  Exact: P1={p1} ({float(p1):.4f}), P2={p2} ({float(p2):.4f}), P3={p3} ({float(p3):.4f})")
    print(f"  MC({hits} obs): P1={mc_p1:.4f}, P2={mc_p2:.4f}, P3={mc_p3:.4f}")
    print("  [PASS] logic_1 exact & Monte Carlo verification matched.\n")


def verify_logic_2(gt: dict) -> None:
    print("=== 5. Exact DP & Period Proof Verification of logic_2 ===")
    moves = (1, 4, 7)

    @lru_cache(None)
    def win(n: int, last: int) -> bool:
        for m in moves:
            if m != last and m <= n:
                if not win(n - m, m):
                    return True
        return False

    losing_1_20 = [n for n in range(1, 21) if not win(n, 0)]
    losing_count_2026 = sum(1 for n in range(1, 2027) if not win(n, 0))
    n2026_win = win(2026, 0)
    fm_14 = [m for m in moves if m <= 14 and not win(14 - m, m)]
    fm_22 = [m for m in moves if m <= 22 and not win(22 - m, m)]

    states = [tuple(win(n, m) for m in moves) for n in range(2100)]
    # Verify exact period 8 starts strictly at n = 8 (does NOT hold at n = 7)
    assert states[7] != states[15], "S(7) must differ from S(15)!"
    assert states[7] == (True, True, True) and states[15] == (True, True, False)
    # Induction base: 7 consecutive identical state triples S(8..14) == S(16..22)
    assert all(states[k] == states[k + 8] for k in range(8, 15))
    # Verify holds across entire range 8..2090
    assert all(states[k] == states[k + 8] for k in range(8, 2090))

    assert losing_1_20 == gt["losing_1_to_20"] == [5, 8, 10, 13, 16, 18]
    assert losing_count_2026 == gt["losing_count_1_to_2026"] == 759
    assert n2026_win is False
    assert fm_14 == gt["first_moves_14"] == [1, 4]
    assert fm_22 == gt["first_moves_22"] == [1, 4, 7]

    print(f"  losing(1..20) = {losing_1_20}")
    print(f"  losing_count(1..2026) = {losing_count_2026}")
    print(f"  win(2026, init) = {n2026_win} (后手必胜)")
    print(f"  S(7)={states[7]} vs S(15)={states[15]}; period=8 strictly starts at n>=8")
    print(f"  first_moves(14)={fm_14} vs first_moves(22)={fm_22}")
    print("  [PASS] logic_2 exact DP & period induction verified.\n")


def main() -> int:
    tasks = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
    by_id = check_schema_and_hygiene(tasks)
    verify_code_1(extract_fenced_code(by_id["code_1"]["prompt"], "js"))
    verify_code_2(extract_fenced_code(by_id["code_2"]["prompt"], "python"))
    verify_logic_1(by_id["logic_1"]["ground_truth"])
    verify_logic_2(by_id["logic_2"]["ground_truth"])
    print("ALL BENCHMARK GROUND TRUTH CHECKS PASSED 100%!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
