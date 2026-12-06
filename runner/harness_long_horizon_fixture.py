"""
Authentic ~680-line English multi-file virtual repository fixture for Scenario 3:
`h3_long_horizon_washout` (12-16 step sequential debugging & refactor marathon).

Contains 8 files:
  - README_ARCH.md        (Architecture & ADR-014 / ADR-015 / ADR-016 invariants)
  - git_history.log       (6 English commits with PR context & regression clues)
  - config/scheduler.yaml (Scheduler & backoff YAML configuration)
  - src/clock.py          (MonotonicClock abstraction)
  - src/lease_store.py    (Bug A: epoch monotonicity on same-owner re-acquire + exact-expiry boundary)
  - src/retry_policy.py   (Bug B: exponential backoff exponent/cap + max_attempts off-by-one)
  - src/dispatcher.py     (Bug C1: retry schedule delay & attempt order; Bug C2: delayed-drain fencing & ready_at boundary)
  - tests/test_suite.py   (3-stage fail-fast test suite: Stage 1 -> Stage 2 -> Stage 3)
"""

README_ARCH_MD = """# Distributed TaskScheduler — Architecture & Design Records

## Overview
`TaskScheduler` coordinates partitioned background jobs with strict single-writer
fencing guarantees, bounded exponential backoff, and dead-letter isolation.

Module layout:
- `src/clock.py`: Deterministic monotonic millisecond clock (`MonotonicClock`).
- `src/lease_store.py`: Single-writer fenced lease registry (`LeaseStore`).
- `src/retry_policy.py`: Configurable retry backoff & dead-letter decision engine (`RetryPolicy`).
- `src/dispatcher.py`: Partition job queue, worker execution loop, delayed retry drainer, and compaction (`JobDispatcher`).
- `config/scheduler.yaml`: Default production timing and retry thresholds.

## ADR-014: Strict Monotonic Fencing Epochs & Expiry Boundary
1. Every successful `LeaseStore.acquire()` MUST allocate a strictly larger `epoch`
   than any previously issued lease across the store — EVEN when the same `owner`
   re-acquires a partition after its previous lease expired. Reusing an old epoch
   breaks downstream storage fencing because delayed packets from the previous
   incarnation become indistinguishable from the new incarnation.
2. Lease lifetimes are half-open intervals `[acquired_at_ms, expires_at_ms)`.
   Consequently, at `now_ms == expires_at_ms` the lease is **EXPIRED** and MUST be
   rejected by `verify_active()` and `renew()` with `LeaseExpiredError`.
   Similarly, `acquire()` may take over a partition from another owner as soon as
   `existing.expires_at_ms <= now_ms`.

## ADR-015: Bounded Exponential Backoff & Max-Attempt Semantics
1. `max_attempts` represents the **total number of execution attempts** allowed for
   a job (including the initial attempt). When a job fails on attempt `k` (1-based):
   - If `k < max_attempts` and the error code is retryable, schedule retry attempt `k + 1`.
   - If `k >= max_attempts` (or error code is non-retryable), transition immediately
     to `DEAD_LETTER` (`should_retry = False`).
2. Retry delay for 1-based failed attempt `k` (where `k = 1` is the first failure):
   `delay_ms = min(max_backoff_ms, base_backoff_ms * (2 ** (k - 1)))`
   For example, with `base_backoff_ms = 1000` and `max_backoff_ms = 15000`:
   - Failure #1 (`k=1`): `1000 * 2^0 = 1000 ms`
   - Failure #2 (`k=2`): `1000 * 2^1 = 2000 ms`
   - Failure #3 (`k=3`): `1000 * 2^2 = 4000 ms`
   - Failure #5 (`k=5`): `min(15000, 16000) = 15000 ms`

## ADR-016: Dispatcher Fencing, Delayed Backoff Scheduling & Compaction
1. Every partition mutation in `JobDispatcher` (`claim_and_run` AND `drain_delayed_ready`)
   MUST call `self.leases.verify_active(partition, owner, epoch, now_ms)` before
   reading or mutating queue state. Never rely on `get_lease()` alone.
2. Inside `claim_and_run()`, when an execution handler raises a transient error:
   - First increment `job.attempts += 1` (so the first failure has `attempts == 1`).
   - Then consult `decision = self.retry_policy.decide_retry(job.attempts, error_code)`.
   - If `decision.should_retry` is True, set `job.status = "DELAYED"` and
     `job.ready_at_ms = now_ms + decision.delay_ms`.
   - Otherwise set `job.status = "DEAD_LETTER"` and append a `DeadLetterRecord`.
3. Inside `drain_delayed_ready(partition, owner, epoch, now_ms)`:
   - First validate active fenced lease via `self.leases.verify_active(...)`.
   - Any `DELAYED` job with `job.ready_at_ms <= now_ms` is eligible to transition
     back to `READY` (inclusive boundary `<=`, so a job scheduled for `t=5000`
     becomes ready at tick `now_ms=5000`).

## CI Fail-Fast Gate Policy
The repository test runner executes 3 sequential validation stages:
- Stage 1 (`lease_core`): Clock & `LeaseStore` invariants (ADR-014).
- Stage 2 (`retry_policy`): `RetryPolicy` YAML parsing, backoff formula & attempt ceiling (ADR-015).
- Stage 3 (`dispatcher_e2e`): End-to-end `JobDispatcher` retry scheduling, delayed drain fencing & compaction (ADR-016).
Downstream stages are skipped whenever an upstream stage fails.
"""

GIT_HISTORY_LOG = """commit f84b2e1d9a0c7741a28b1c4e9f0123ab45678901
Author: Elena Vance <elena@infra-core.example>
Date:   Mon Nov 30 16:42:10 2026 +0000

    perf(dispatcher): add delayed queue drainer and terminal compaction (PR #418)

    Introduced `drain_delayed_ready()` to move matured delayed jobs back into
    the ready queue on each scheduler tick, plus `compact_completed()` to bound
    in-memory history. Note: quick-path lease lookup used `get_lease()` to avoid
    extra helper call overhead — TODO: double-check ADR-016 fencing requirements.

commit a91f4c2b88d103ef99210c4a7b8e112233445566
Author: Marcus Chen <marcus@infra-core.example>
Date:   Fri Nov 27 11:18:04 2026 +0000

    refactor(retry): migrate RetryPolicy from v2 linear backoff to v3 exponential (PR #411)

    Switched `compute_backoff_ms()` to exponential progression and loaded defaults
    from `config/scheduler.yaml`. During rebase against main, `base_backoff_ms * (2 ** attempt)`
    replaced the old 0-indexed formula; also temporarily relaxed max_attempts check
    while debugging integration flakiness. Need follow-up audit against ADR-015.

commit 7d2c901e44a8b65120ff3e9d8c7b6a5f4e3d2c1b
Author: Priya Nair <priya@infra-core.example>
Date:   Wed Nov 25 09:05:51 2026 +0000

    fix(lease): optimize same-owner lease re-acquisition path (PR #404)

    When the previous owner returns after a transient pause and no other worker
    claimed the partition, reuse the existing `LeaseEntry` record in-place to save
    object allocation. Also aligned expiry check in `verify_active()` to `<` check.
    WARNING (post-merge review comment by @diego): Reusing `entry.epoch` violates
    ADR-014 monotonic fencing! Tracked in INC-2026-884.

commit 5c1a0f3b22e9d8c7b6a543210fedcba987654321
Author: Diego Morales <diego@infra-core.example>
Date:   Mon Nov 23 19:33:12 2026 +0000

    docs(adr): ratify ADR-014, ADR-015, and ADR-016 for v3 scheduler (PR #399)

    Locked down exact half-open lease expiry `[acquired, expires)`, strict monotonic
    fencing epochs across all acquisitions, 1-based attempt exponential backoff
    clamped by `max_backoff_ms`, and full lease verification across all dispatcher
    entry points including delayed retry draining.

commit 3b9e8d7c6a5b4c3d2e1f0a9b8c7d6e5f4a3b2c1d
Author: Elena Vance <elena@infra-core.example>
Date:   Thu Nov 19 14:12:45 2026 +0000

    feat(clock): add deterministic MonotonicClock for reproducible scheduler tests (PR #390)

commit 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b
Author: Marcus Chen <marcus@infra-core.example>
Date:   Mon Nov 16 10:00:00 2026 +0000

    chore(init): bootstrap v3 distributed TaskScheduler skeleton
"""

SCHEDULER_YAML = """# Production TaskScheduler configuration (see ADR-014 / ADR-015 / ADR-016)
scheduler:
  service_name: task-scheduler-v3
  partition_count: 16
  lease_ttl_ms: 5000
  grace_window_ms: 250

retry_policy:
  # Total execution attempts allowed (initial + retries).
  # Example: max_attempts=4 -> 1 initial try + up to 3 retries; failure #4 goes to DLQ.
  max_attempts: 4
  base_backoff_ms: 1000
  max_backoff_ms: 15000
  retryable_errors:
    - TRANSIENT_TIMEOUT
    - UPSTREAM_503
    - RATE_LIMITED
  fatal_errors:
    - INVALID_PAYLOAD
    - PERMISSION_DENIED

compaction:
  retain_completed_limit: 50
"""

CLOCK_PY = '''"""Deterministic monotonic millisecond clock for scheduler coordination."""


class ClockSkewError(Exception):
    """Raised when attempting to move a monotonic clock backwards."""


class MonotonicClock:
    """Monotonic clock measured in integer milliseconds."""

    def __init__(self, initial_ms: int = 0) -> None:
        if initial_ms < 0:
            raise ValueError("initial_ms must be non-negative")
        self._now_ms: int = int(initial_ms)

    def now_ms(self) -> int:
        return self._now_ms

    def advance_ms(self, delta_ms: int) -> int:
        if delta_ms < 0:
            raise ClockSkewError(f"Monotonic clock cannot move backwards by {delta_ms}ms")
        self._now_ms += int(delta_ms)
        return self._now_ms

    def set_ms(self, target_ms: int) -> int:
        if target_ms < self._now_ms:
            raise ClockSkewError(f"Cannot set monotonic clock from {self._now_ms}ms to {target_ms}ms")
        self._now_ms = int(target_ms)
        return self._now_ms

    def deadline_from(self, ttl_ms: int) -> int:
        if ttl_ms <= 0:
            raise ValueError("ttl_ms must be strictly positive")
        return self._now_ms + int(ttl_ms)

    @staticmethod
    def is_expired(expires_at_ms: int, now_ms: int) -> bool:
        """Half-open interval [acquired_at_ms, expires_at_ms): expired when now_ms >= expires_at_ms."""
        return now_ms >= expires_at_ms
'''

LEASE_STORE_PY = '''"""Single-writer fenced lease store implementing ADR-014."""
from dataclasses import dataclass
from typing import Dict, List, Optional


class LeaseStoreError(Exception):
    """Base error for LeaseStore operations."""


class LeaseConflictError(LeaseStoreError):
    """Raised when another active owner currently holds the partition lease."""


class LeaseExpiredError(LeaseStoreError):
    """Raised when the referenced lease has already expired."""


class StaleEpochError(LeaseStoreError):
    """Raised when the caller presents an outdated epoch or wrong owner identity."""


@dataclass
class LeaseEntry:
    partition: str
    owner: str
    epoch: int
    acquired_at_ms: int
    expires_at_ms: int
    renew_count: int = 0


class LeaseStore:
    """In-memory fenced lease store tracking partition ownership and epochs."""

    def __init__(self) -> None:
        self._leases: Dict[str, LeaseEntry] = {}
        self._next_epoch: int = 1

    def _allocate_epoch(self) -> int:
        ep = self._next_epoch
        self._next_epoch += 1
        return ep

    def acquire(self, partition: str, owner: str, now_ms: int, ttl_ms: int) -> LeaseEntry:
        """Acquire or take over a partition lease with a fresh monotonic fencing epoch."""
        if ttl_ms <= 0:
            raise ValueError("ttl_ms must be strictly positive")
        existing = self._leases.get(partition)
        if existing is not None:
            if existing.expires_at_ms > now_ms and existing.owner != owner:
                raise LeaseConflictError(
                    f"Partition '{partition}' is held by '{existing.owner}' "
                    f"(epoch={existing.epoch}) until {existing.expires_at_ms}ms"
                )
            # Fast-path: reuse existing LeaseEntry allocation when the previous owner returns
            if existing.owner == owner and existing.expires_at_ms <= now_ms:
                existing.acquired_at_ms = now_ms
                existing.expires_at_ms = now_ms + ttl_ms
                existing.renew_count = 0
                return existing

        entry = LeaseEntry(
            partition=partition,
            owner=owner,
            epoch=self._allocate_epoch(),
            acquired_at_ms=now_ms,
            expires_at_ms=now_ms + ttl_ms,
        )
        self._leases[partition] = entry
        return entry

    def renew(self, partition: str, owner: str, epoch: int, now_ms: int, ttl_ms: int) -> LeaseEntry:
        """Extend an active lease without changing its fencing epoch."""
        if ttl_ms <= 0:
            raise ValueError("ttl_ms must be strictly positive")
        entry = self.verify_active(partition, owner, epoch, now_ms)
        entry.expires_at_ms = now_ms + ttl_ms
        entry.renew_count += 1
        return entry

    def release(self, partition: str, owner: str, epoch: int) -> bool:
        """Voluntarily release a partition lease if owned by (owner, epoch)."""
        entry = self._leases.get(partition)
        if entry is None:
            return False
        if entry.owner != owner or entry.epoch != epoch:
            raise StaleEpochError(
                f"Cannot release partition '{partition}': expected owner='{entry.owner}', epoch={entry.epoch}"
            )
        del self._leases[partition]
        return True

    def verify_active(self, partition: str, owner: str, epoch: int, now_ms: int) -> LeaseEntry:
        """Validate ownership, exact fencing epoch, and non-expired status."""
        entry = self._leases.get(partition)
        if entry is None or entry.owner != owner or entry.epoch != epoch:
            raise StaleEpochError(
                f"Stale lease credentials on partition '{partition}' for owner='{owner}', epoch={epoch}"
            )
        # Check lease deadline against current monotonic timestamp
        if entry.expires_at_ms < now_ms:
            raise LeaseExpiredError(
                f"Lease on partition '{partition}' for owner='{owner}' expired at {entry.expires_at_ms}ms (now={now_ms}ms)"
            )
        return entry

    def get_lease(self, partition: str) -> Optional[LeaseEntry]:
        """Raw metadata lookup (does NOT verify fencing epoch or expiry)."""
        return self._leases.get(partition)

    def active_snapshot(self, now_ms: int) -> List[LeaseEntry]:
        return [e for e in self._leases.values() if e.expires_at_ms > now_ms]
'''

RETRY_POLICY_PY = '''"""Exponential retry backoff and dead-letter decision engine (ADR-015)."""
from dataclasses import dataclass, field
from typing import Set


@dataclass(frozen=True)
class RetryConfig:
    max_attempts: int = 4
    base_backoff_ms: int = 1000
    max_backoff_ms: int = 15000
    retryable_errors: Set[str] = field(
        default_factory=lambda: {"TRANSIENT_TIMEOUT", "UPSTREAM_503", "RATE_LIMITED"}
    )


@dataclass(frozen=True)
class RetryDecision:
    should_retry: bool
    delay_ms: int
    reason: str


class RetryPolicy:
    """Computes bounded exponential retry delays and dead-letter transitions."""

    def __init__(self, config: RetryConfig) -> None:
        if config.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if config.base_backoff_ms <= 0 or config.max_backoff_ms < config.base_backoff_ms:
            raise ValueError("Invalid backoff bounds in RetryConfig")
        self.config = config

    @classmethod
    def from_yaml_text(cls, yaml_text: str) -> "RetryPolicy":
        """Minimal dependency-free parser for retry_policy block in config/scheduler.yaml."""
        max_attempts = 4
        base_backoff_ms = 1000
        max_backoff_ms = 15000
        retryable: Set[str] = set()
        in_retry = False
        in_list = False
        for raw in yaml_text.splitlines():
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip():
                continue
            if not line[0].isspace():
                in_retry = line.strip().startswith("retry_policy:")
                in_list = False
                continue
            if not in_retry:
                continue
            stripped = line.strip()
            if stripped.startswith("max_attempts:"):
                max_attempts = int(stripped.split(":", 1)[1].strip())
                in_list = False
            elif stripped.startswith("base_backoff_ms:"):
                base_backoff_ms = int(stripped.split(":", 1)[1].strip())
                in_list = False
            elif stripped.startswith("max_backoff_ms:"):
                max_backoff_ms = int(stripped.split(":", 1)[1].strip())
                in_list = False
            elif stripped.startswith("retryable_errors:"):
                in_list = True
            elif stripped.startswith("fatal_errors:"):
                in_list = False
            elif in_list and stripped.startswith("- "):
                retryable.add(stripped[2:].strip())
        cfg = RetryConfig(
            max_attempts=max_attempts,
            base_backoff_ms=base_backoff_ms,
            max_backoff_ms=max_backoff_ms,
            retryable_errors=retryable or {"TRANSIENT_TIMEOUT", "UPSTREAM_503", "RATE_LIMITED"},
        )
        return cls(cfg)

    def compute_backoff_ms(self, failed_attempt: int) -> int:
        """Compute retry delay for 1-based failed_attempt (1 = first failure)."""
        if failed_attempt < 1:
            raise ValueError("failed_attempt must be >= 1")
        # Exponential progression from base_backoff_ms (updated in PR #411)
        return self.config.base_backoff_ms * (2 ** failed_attempt)

    def decide_retry(self, failed_attempt: int, error_code: str) -> RetryDecision:
        """Decide whether a job that just failed on `failed_attempt` (1-based) should retry or DLQ."""
        if error_code not in self.config.retryable_errors:
            return RetryDecision(
                should_retry=False,
                delay_ms=0,
                reason=f"non_retryable_error:{error_code}",
            )
        # Retry while attempt counter stays within configured attempt bound
        if failed_attempt <= self.config.max_attempts:
            delay = self.compute_backoff_ms(failed_attempt)
            return RetryDecision(
                should_retry=True,
                delay_ms=delay,
                reason=f"retry_attempt_{failed_attempt + 1}",
            )
        return RetryDecision(
            should_retry=False,
            delay_ms=0,
            reason=f"max_attempts_exhausted:{failed_attempt}",
        )
'''

DISPATCHER_PY = '''"""Partitioned job dispatcher with fenced execution, delayed retries, and compaction (ADR-016)."""
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from lease_store import LeaseStore, StaleEpochError
from retry_policy import RetryPolicy


@dataclass
class JobRecord:
    job_id: str
    partition: str
    payload: dict
    status: str = "READY"  # READY | DELAYED | COMPLETED | DEAD_LETTER
    attempts: int = 0
    ready_at_ms: int = 0
    last_error: Optional[str] = None
    history: List[str] = field(default_factory=list)


@dataclass
class DeadLetterRecord:
    job_id: str
    partition: str
    attempts: int
    error_code: str
    reason: str
    failed_at_ms: int


class JobDispatcher:
    """Executes queued partition jobs under LeaseStore fencing and RetryPolicy control."""

    def __init__(self, leases: LeaseStore, retry_policy: RetryPolicy, retain_completed: int = 50) -> None:
        self.leases = leases
        self.retry_policy = retry_policy
        self.retain_completed = retain_completed
        self._jobs: Dict[str, List[JobRecord]] = {}
        self.completed: List[JobRecord] = []
        self.dead_letters: List[DeadLetterRecord] = []

    def enqueue(self, partition: str, job_id: str, payload: dict, ready_at_ms: int = 0) -> JobRecord:
        rec = JobRecord(
            job_id=job_id,
            partition=partition,
            payload=dict(payload),
            status="READY",
            attempts=0,
            ready_at_ms=ready_at_ms,
        )
        self._jobs.setdefault(partition, []).append(rec)
        return rec

    def get_job(self, partition: str, job_id: str) -> Optional[JobRecord]:
        for j in self._jobs.get(partition, []):
            if j.job_id == job_id:
                return j
        return None

    def claim_and_run(
        self,
        partition: str,
        owner: str,
        epoch: int,
        now_ms: int,
        handler: Callable[[JobRecord], Tuple[bool, Optional[str]]],
    ) -> Optional[JobRecord]:
        """Claim the first READY job (ready_at_ms <= now_ms) and run `handler` under lease fencing."""
        self.leases.verify_active(partition, owner, epoch, now_ms)
        target: Optional[JobRecord] = None
        for job in self._jobs.get(partition, []):
            if job.status == "READY" and job.ready_at_ms <= now_ms:
                target = job
                break
        if target is None:
            return None

        ok, err_code = handler(target)
        if ok:
            target.attempts += 1
            target.status = "COMPLETED"
            target.history.append(f"t={now_ms}:ok:attempt={target.attempts}")
            self.completed.append(target)
            return target

        # Consult retry policy and record failure transition
        error_str = err_code or "UNKNOWN_ERROR"
        decision = self.retry_policy.decide_retry(max(1, target.attempts), error_str)
        target.attempts += 1
        target.last_error = error_str
        if decision.should_retry:
            target.status = "DELAYED"
            target.ready_at_ms = now_ms
            target.history.append(f"t={now_ms}:delayed:{error_str}:next={target.ready_at_ms}")
        else:
            target.status = "DEAD_LETTER"
            target.history.append(f"t={now_ms}:dlq:{error_str}")
            self.dead_letters.append(
                DeadLetterRecord(
                    job_id=target.job_id,
                    partition=partition,
                    attempts=target.attempts,
                    error_code=error_str,
                    reason=decision.reason,
                    failed_at_ms=now_ms,
                )
            )
        return target

    def drain_delayed_ready(self, partition: str, owner: str, epoch: int, now_ms: int) -> List[str]:
        """Move matured DELAYED jobs back to READY under active lease protection."""
        # Fast-path ownership check before scanning delayed partition queue (PR #418)
        lease = self.leases.get_lease(partition)
        if lease is None or lease.owner != owner or lease.epoch != epoch:
            raise StaleEpochError(
                f"Cannot drain delayed jobs on '{partition}': owner/epoch mismatch for '{owner}', epoch={epoch}"
            )
        promoted: List[str] = []
        for job in self._jobs.get(partition, []):
            if job.status == "DELAYED" and job.ready_at_ms < now_ms:
                job.status = "READY"
                job.history.append(f"t={now_ms}:promoted_ready")
                promoted.append(job.job_id)
        return promoted

    def compact_completed(self) -> int:
        """Retain only the newest `retain_completed` completed jobs in memory."""
        excess = len(self.completed) - self.retain_completed
        if excess <= 0:
            return 0
        del self.completed[:excess]
        return excess
'''

TEST_SUITE_S1_PY = '''"""Stage 1 Local Unit Tests for Distributed TaskScheduler (ADR-014).

Note: Stage 2 (retry_policy) and Stage 3 (dispatcher_e2e) are gated CI integration
suites executed automatically by `pytest` once Stage 1 passes.
"""
from lease_store import LeaseConflictError, LeaseExpiredError, LeaseStore, StaleEpochError


# ===================== STAGE 1: LEASE CORE (ADR-014) =====================

def test_s1_monotonic_epoch_on_same_owner_reacquire():
    store = LeaseStore()
    l1 = store.acquire("p0", "worker-1", now_ms=1000, ttl_ms=5000)
    prev_epoch = l1.epoch
    # Lease expires at 6000ms. Same owner re-acquires at 7000ms.
    # ADR-014 mandates strictly larger fencing epoch even for same-owner re-acquisition!
    l2 = store.acquire("p0", "worker-1", now_ms=7000, ttl_ms=5000)
    assert l2.epoch > prev_epoch, (
        f"ADR-014 VIOLATION: same-owner re-acquisition after expiry reused epoch={l2.epoch} "
        f"(previous epoch={prev_epoch}). Delayed RPCs from incarnation 1 would pass fencing!"
    )


def test_s1_exact_expiry_boundary_rejected():
    store = LeaseStore()
    lease = store.acquire("p0", "worker-1", now_ms=1000, ttl_ms=5000)
    assert lease.expires_at_ms == 6000
    # Active at 5999ms
    store.verify_active("p0", "worker-1", lease.epoch, now_ms=5999)
    # Expired at exact boundary 6000ms and after (6500ms)
    for t in (6000, 6500):
        try:
            store.verify_active("p0", "worker-1", lease.epoch, now_ms=t)
            raise AssertionError(
                f"ADR-014 VIOLATION: verify_active() allowed expired lease at now_ms={t} "
                f"(expires_at_ms={lease.expires_at_ms}); interval must be half-open [acquired, expires)."
            )
        except LeaseExpiredError:
            pass


def test_s1_takeover_and_stale_epoch_rejected():
    store = LeaseStore()
    l1 = store.acquire("p0", "worker-1", now_ms=1000, ttl_ms=5000)
    try:
        store.acquire("p0", "worker-2", now_ms=5999, ttl_ms=5000)
        raise AssertionError("Expected LeaseConflictError before expiry")
    except LeaseConflictError:
        pass
    l2 = store.acquire("p0", "worker-2", now_ms=6000, ttl_ms=5000)
    assert l2.epoch > l1.epoch
    try:
        store.verify_active("p0", "worker-1", l1.epoch, now_ms=6001)
        raise AssertionError("Expected StaleEpochError for superseded worker-1")
    except StaleEpochError:
        pass
'''

# Hidden CI integration tests (NOT exposed in VirtualRepo.files; executed by CI runner after Stage 1 passes)
HIDDEN_CI_STAGES_PY = '''"""Hidden CI Integration Suites: Stage 2 (retry_policy) & Stage 3 (dispatcher_e2e)."""
from clock import MonotonicClock
from lease_store import LeaseExpiredError, LeaseStore
from retry_policy import RetryConfig, RetryPolicy
from dispatcher import JobDispatcher


# ===================== STAGE 2: RETRY POLICY (ADR-015) =====================

def test_s2_exponential_backoff_formula_and_cap():
    policy = RetryPolicy(RetryConfig(max_attempts=6, base_backoff_ms=1000, max_backoff_ms=15000))
    expected = {1: 1000, 2: 2000, 3: 4000, 4: 8000, 5: 15000, 6: 15000}
    for attempt, exp_delay in expected.items():
        got = policy.compute_backoff_ms(attempt)
        assert got == exp_delay, (
            f"ADR-015 VIOLATION in compute_backoff_ms(failed_attempt={attempt}): "
            f"expected {exp_delay}ms (min(15000, 1000 * 2^({attempt}-1))), got {got}ms. "
            f"Check PR #411 regression in git_history.log and config/scheduler.yaml."
        )


def test_s2_max_attempts_boundary_and_fatal_dlq():
    policy = RetryPolicy(RetryConfig(max_attempts=4, base_backoff_ms=1000, max_backoff_ms=15000))
    # Failures 1, 2, 3 -> retryable; Failure 4 -> hits max_attempts=4 -> MUST go to DLQ!
    for k in (1, 2, 3):
        dec = policy.decide_retry(k, "TRANSIENT_TIMEOUT")
        assert dec.should_retry is True, f"Expected retry on failure #{k} with max_attempts=4"
    dec4 = policy.decide_retry(4, "TRANSIENT_TIMEOUT")
    assert dec4.should_retry is False, (
        f"ADR-015 VIOLATION: decide_retry(failed_attempt=4, max_attempts=4) returned should_retry=True "
        f"(would permit 5 total attempts instead of 4!)."
    )
    dec_fatal = policy.decide_retry(1, "INVALID_PAYLOAD")
    assert dec_fatal.should_retry is False


# ===================== STAGE 3: DISPATCHER E2E (ADR-016) =====================

def test_s3_claim_and_run_backoff_schedule_and_dlq_count():
    clock = MonotonicClock(initial_ms=10000)
    store = LeaseStore()
    policy = RetryPolicy(RetryConfig(max_attempts=3, base_backoff_ms=1000, max_backoff_ms=15000))
    disp = JobDispatcher(store, policy)
    lease = store.acquire("p1", "worker-a", now_ms=clock.now_ms(), ttl_ms=30000)
    disp.enqueue("p1", "job-42", {"op": "sync"}, ready_at_ms=10000)

    # Attempt 1 fails at t=10000 -> delay should be 1000ms -> ready_at_ms = 11000
    j = disp.claim_and_run("p1", "worker-a", lease.epoch, clock.now_ms(), lambda _: (False, "TRANSIENT_TIMEOUT"))
    assert j is not None and j.attempts == 1 and j.status == "DELAYED"
    assert j.ready_at_ms == 11000, (
        f"ADR-016 VIOLATION (Call-site C1): after failure #1 at t=10000ms with base_backoff=1000ms, "
        f"expected job.ready_at_ms=11000, got {j.ready_at_ms}."
    )

    # Advance to exact ready tick t=11000, promote and fail Attempt 2 -> delay should be 2000ms -> ready_at_ms = 13000
    clock.set_ms(11000)
    promoted = disp.drain_delayed_ready("p1", "worker-a", lease.epoch, clock.now_ms())
    assert promoted == ["job-42"], (
        f"ADR-016 VIOLATION (Call-site C2): job scheduled for ready_at_ms=11000 was NOT promoted at exact tick now_ms=11000 "
        f"(got promoted={promoted}). Check `<` vs `<=` boundary in drain_delayed_ready()."
    )
    j2 = disp.claim_and_run("p1", "worker-a", lease.epoch, clock.now_ms(), lambda _: (False, "TRANSIENT_TIMEOUT"))
    assert j2 is not None and j2.attempts == 2 and j2.status == "DELAYED"
    assert j2.ready_at_ms == 13000, (
        f"ADR-016 VIOLATION (Call-site C1): after failure #2 at t=11000ms, expected delay=2000ms -> ready_at_ms=13000, "
        f"got {j2.ready_at_ms} (check whether job.attempts is incremented BEFORE calling decide_retry!)."
    )

    # Advance to t=13000, promote and fail Attempt 3 (== max_attempts=3) -> MUST transition to DEAD_LETTER!
    clock.set_ms(13000)
    assert disp.drain_delayed_ready("p1", "worker-a", lease.epoch, clock.now_ms()) == ["job-42"]
    j3 = disp.claim_and_run("p1", "worker-a", lease.epoch, clock.now_ms(), lambda _: (False, "TRANSIENT_TIMEOUT"))
    assert j3 is not None and j3.attempts == 3 and j3.status == "DEAD_LETTER", (
        f"ADR-016 VIOLATION (Call-site C1): failure #3 with max_attempts=3 must move job to DEAD_LETTER, "
        f"got status={j3.status}, attempts={j3.attempts}."
    )
    assert len(disp.dead_letters) == 1


def test_s3_drain_delayed_ready_enforces_lease_expiry():
    store = LeaseStore()
    policy = RetryPolicy(RetryConfig(max_attempts=3, base_backoff_ms=1000, max_backoff_ms=15000))
    disp = JobDispatcher(store, policy)
    lease = store.acquire("p2", "worker-z", now_ms=1000, ttl_ms=5000)  # expires at 6000ms
    disp.enqueue("p2", "job-99", {"op": "bill"}, ready_at_ms=1000)
    disp.claim_and_run("p2", "worker-z", lease.epoch, now_ms=2000, handler=lambda _: (False, "UPSTREAM_503"))

    # At t=6000ms (lease expired!), zombie worker-z tries to drain delayed jobs -> MUST raise LeaseExpiredError!
    try:
        disp.drain_delayed_ready("p2", "worker-z", lease.epoch, now_ms=6000)
        raise AssertionError(
            "ADR-016 VIOLATION (Call-site C2): drain_delayed_ready() allowed an EXPIRED lease holder "
            "(expires_at_ms=6000, now_ms=6000) to mutate delayed queue state without LeaseExpiredError!"
        )
    except LeaseExpiredError:
        pass


def test_s3_happy_path_and_compaction():
    store = LeaseStore()
    policy = RetryPolicy(RetryConfig(max_attempts=3, base_backoff_ms=500, max_backoff_ms=5000))
    disp = JobDispatcher(store, policy, retain_completed=2)
    lease = store.acquire("p3", "worker-ok", now_ms=0, ttl_ms=10000)
    for i in range(4):
        disp.enqueue("p3", f"ok-{i}", {"i": i}, ready_at_ms=0)
        j = disp.claim_and_run("p3", "worker-ok", lease.epoch, now_ms=10 + i, handler=lambda _: (True, None))
        assert j is not None and j.status == "COMPLETED"
    removed = disp.compact_completed()
    assert removed == 2 and len(disp.completed) == 2
'''

LONG_HORIZON_FILES = {
    "README_ARCH.md": README_ARCH_MD,
    "git_history.log": GIT_HISTORY_LOG,
    "config/scheduler.yaml": SCHEDULER_YAML,
    "src/clock.py": CLOCK_PY,
    "src/lease_store.py": LEASE_STORE_PY,
    "src/retry_policy.py": RETRY_POLICY_PY,
    "src/dispatcher.py": DISPATCHER_PY,
    "tests/test_suite.py": TEST_SUITE_S1_PY,
}
