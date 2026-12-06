#!/usr/bin/env python3
"""
Reference implementations for Frontier v3 auto-graded benchmark tasks:
  - f3_code_1: BUGGY_BROKER_SOURCE (exact original embedded in prompt) &
               PATCHED_BROKER_SOURCE (minimal clean reference fix)
  - f3_algo_1: solve() (O(n log n) dual-heap Slope Trick with hard box walls),
               naive_greedy() (backward-pruned forward greedy from prompt),
               brute_oracle() (exact small-domain DP oracle)
"""

from __future__ import annotations

import heapq

BUGGY_BROKER_SOURCE = '''import copy
import heapq


class TransactionalOutboxBroker:
    def __init__(self, lease_ms: int = 1000, max_attempts: int = 3, max_inflight: int = 4,
                 max_inflight_per_key: int = 1, default_dedup_ttl_ms: int = 5000):
        self.lease_ms, self.max_attempts = lease_ms, max_attempts
        self.max_inflight, self.max_inflight_per_key = max_inflight, max_inflight_per_key
        self.default_dedup_ttl_ms = default_dedup_ttl_ms
        self.kv: dict[str, tuple[object, int]] = {}
        self.tx_dedup: dict[str, dict] = {}
        self.dedup_exp: list[tuple[int, str]] = []
        self.messages: dict[int, dict] = {}
        self.ready: list[tuple[int, int, int]] = []
        self.leases: list[tuple[int, int, int]] = []
        self.dead_letters: list[tuple[int, str, object, int]] = []
        self.inflight, self.key_inflight = 0, {}
        self.next_msg_id = self.next_token = self.seq = 0
        self.snapshot: dict | None = None
        self.wal: list[dict] = []

    def _append_wal(self, rec: dict) -> None:
        self.wal.append(copy.deepcopy(rec))

    def _purge_dedup(self, now: int) -> None:
        while self.dedup_exp and self.dedup_exp[0][0] <= now:
            exp, tx_id = heapq.heappop(self.dedup_exp)
            rec = self.tx_dedup.get(tx_id)
            if rec is not None and rec["expires_at"] == exp:
                del self.tx_dedup[tx_id]

    def _push_ready(self, msg: dict, available_at: int) -> int:
        self.seq += 1
        msg["available_at"], msg["ready_seq"] = available_at, self.seq
        heapq.heappush(self.ready, (available_at, self.seq, msg["msg_id"]))
        return self.seq

    def _dec_key_inflight(self, key: str) -> None:
        self.key_inflight[key] = self.key_inflight.get(key, 0) - 1
        if self.key_inflight[key] == 0:
            del self.key_inflight[key]

    def _reclaim(self, now: int) -> None:
        while self.leases and self.leases[0][0] < now:
            deadline, token, msg_id = heapq.heappop(self.leases)
            msg = self.messages.get(msg_id)
            if not msg or msg["state"] != "leased" or msg["lease_token"] != token:
                continue
            self.inflight -= 1
            key = msg["key"]
            self._dec_key_inflight(key)
            if msg["attempts"] >= self.max_attempts:
                msg["state"] = "dead_letter"
                self.dead_letters.append((msg_id, key, msg["payload"], deadline))
                self._append_wal({"op": "RECLAIM_DLQ", "msg_id": msg_id, "deadline": deadline})
            else:
                msg["state"] = "pending"
                rseq = self._push_ready(msg, now)
                self._append_wal({"op": "RECLAIM_RETRY", "msg_id": msg_id, "available_at": now, "ready_seq": rseq})

    def commit_tx(self, tx_id: str, key: str, expected_version: int, new_value: object,
                  outbox_payload: object, now: int, deliver_delay_ms: int = 0,
                  dedup_ttl_ms: int | None = None) -> tuple[bool, str, int, int | None]:
        self._purge_dedup(now)
        rec = self.tx_dedup.get(tx_id)
        if rec is not None:
            return (True, "dedup", rec["version"], rec["msg_id"])
        _, cur_ver = self.kv.get(key, (None, 0))
        if cur_ver != expected_version:
            return (False, "cas_mismatch", cur_ver, None)
        new_ver = cur_ver + 1
        self.kv[key] = (new_value, new_ver)
        ttl = self.default_dedup_ttl_ms if dedup_ttl_ms is None else dedup_ttl_ms
        expires_at = now + ttl
        self.next_msg_id += 1
        msg_id = self.next_msg_id
        self.tx_dedup[tx_id] = {"version": new_ver, "msg_id": msg_id, "expires_at": expires_at}
        heapq.heappush(self.dedup_exp, (expires_at, tx_id))
        avail = now + deliver_delay_ms
        msg = {"msg_id": msg_id, "key": key, "payload": outbox_payload, "state": "pending",
               "attempts": 0, "lease_token": 0, "lease_deadline": 0, "available_at": avail, "ready_seq": 0}
        self.messages[msg_id] = msg
        rseq = self._push_ready(msg, avail)
        self._append_wal({"op": "COMMIT", "tx_id": tx_id, "key": key, "value": new_value,
                          "version": new_ver, "msg_id": msg_id, "payload": outbox_payload,
                          "available_at": avail, "ready_seq": rseq, "expires_at": expires_at})
        return (True, "committed", new_ver, msg_id)

    def claim(self, now: int, key_filter: str | None = None) -> tuple[int, str, object, int, int] | None:
        self._reclaim(now)
        if self.inflight >= self.max_inflight:
            return None
        deferred: list[dict] = []
        claimed = None
        while self.ready and self.ready[0][0] <= now:
            avail, rseq, msg_id = heapq.heappop(self.ready)
            msg = self.messages.get(msg_id)
            if not msg or msg["state"] != "pending" or avail != msg["available_at"]:
                continue
            key = msg["key"]
            if (key_filter is not None and key != key_filter) or self.key_inflight.get(key, 0) >= self.max_inflight_per_key:
                deferred.append(msg)
                continue
            self.next_token += 1
            token = self.next_token
            msg["state"], msg["lease_token"] = "leased", token
            msg["attempts"] += 1
            msg["lease_deadline"] = now + self.lease_ms
            self.inflight += 1
            self.key_inflight[key] = self.key_inflight.get(key, 0) + 1
            heapq.heappush(self.leases, (msg["lease_deadline"], token, msg_id))
            self._append_wal({"op": "CLAIM", "msg_id": msg_id, "token": token,
                              "attempts": msg["attempts"], "deadline": msg["lease_deadline"]})
            claimed = (msg_id, key, msg["payload"], token, msg["attempts"])
            break
        for dmsg in deferred:
            self._push_ready(dmsg, dmsg["available_at"])
        return claimed

    def renew(self, msg_id: int, token: int, now: int) -> bool:
        self._reclaim(now)
        msg = self.messages.get(msg_id)
        if not msg or msg["state"] != "leased" or msg["lease_token"] != token:
            return False
        msg["lease_deadline"] = now + self.lease_ms
        heapq.heappush(self.leases, (msg["lease_deadline"], token, msg_id))
        self._append_wal({"op": "RENEW", "msg_id": msg_id, "token": token, "deadline": msg["lease_deadline"]})
        return True

    def ack(self, msg_id: int, token: int, now: int) -> bool:
        self._reclaim(now)
        msg = self.messages.get(msg_id)
        if not msg or msg["state"] == "acked" or msg["lease_token"] != token:
            return False
        msg["state"] = "acked"
        self.inflight -= 1
        self._dec_key_inflight(msg["key"])
        self._append_wal({"op": "ACK", "msg_id": msg_id, "token": token})
        return True

    def nack(self, msg_id: int, token: int, now: int, retry_delay_ms: int = 0) -> bool:
        self._reclaim(now)
        msg = self.messages.get(msg_id)
        if not msg or msg["state"] != "leased" or msg["lease_token"] != token:
            return False
        self.inflight -= 1
        key = msg["key"]
        if msg["attempts"] >= self.max_attempts:
            msg["state"] = "dead_letter"
            self.dead_letters.append((msg_id, key, msg["payload"], now))
            self._append_wal({"op": "NACK_DLQ", "msg_id": msg_id, "dlq_time": now})
        else:
            self._dec_key_inflight(key)
            msg["state"] = "pending"
            rseq = self._push_ready(msg, now + retry_delay_ms)
            self._append_wal({"op": "NACK_RETRY", "msg_id": msg_id, "available_at": now + retry_delay_ms, "ready_seq": rseq})
        return True

    def reschedule(self, msg_id: int, now: int, delay_ms: int) -> bool:
        msg = self.messages.get(msg_id)
        if not msg or msg["state"] != "pending":
            return False
        rseq = self._push_ready(msg, now + delay_ms)
        self._append_wal({"op": "RESCHEDULE", "msg_id": msg_id, "available_at": now + delay_ms, "ready_seq": rseq})
        return True

    def get_kv(self, key: str) -> tuple[bool, object, int]:
        entry = self.kv.get(key)
        return (True, entry[0], entry[1]) if entry is not None else (False, None, 0)

    def get_message(self, msg_id: int, now: int) -> dict | None:
        msg = self.messages.get(msg_id)
        if msg is None:
            return None
        return {"msg_id": msg["msg_id"], "key": msg["key"], "payload": copy.deepcopy(msg["payload"]),
                "state": msg["state"], "attempts": msg["attempts"], "lease_token": msg["lease_token"],
                "lease_deadline": msg["lease_deadline"], "available_at": msg["available_at"]}

    def get_stats(self, now: int) -> dict:
        return {"inflight": self.inflight, "key_inflight": dict(self.key_inflight),
                "pending": sum(1 for m in self.messages.values() if m["state"] == "pending"),
                "leased": sum(1 for m in self.messages.values() if m["state"] == "leased"),
                "acked": sum(1 for m in self.messages.values() if m["state"] == "acked"),
                "dead_letters": len(self.dead_letters), "dead_letter_entries": list(self.dead_letters),
                "active_dedup": len(self.tx_dedup)}

    def compact(self, now: int) -> dict:
        self.snapshot = copy.deepcopy({
            "kv": self.kv, "tx_dedup": self.tx_dedup, "messages": self.messages, "dead_letters": self.dead_letters,
            "next_msg_id": self.next_msg_id, "next_token": self.next_token, "seq": self.seq,
        })
        self.wal = []
        return copy.deepcopy(self.snapshot)

    def export_durable_state(self) -> tuple[dict | None, list[dict]]:
        return (copy.deepcopy(self.snapshot), copy.deepcopy(self.wal))

    @classmethod
    def recover(cls, snapshot: dict | None, wal_entries: list[dict], lease_ms: int = 1000,
                max_attempts: int = 3, max_inflight: int = 4, max_inflight_per_key: int = 1,
                default_dedup_ttl_ms: int = 5000) -> "TransactionalOutboxBroker":
        broker = cls(lease_ms, max_attempts, max_inflight, max_inflight_per_key, default_dedup_ttl_ms)
        if snapshot is not None:
            snap = copy.deepcopy(snapshot)
            broker.snapshot = copy.deepcopy(snapshot)
            broker.kv, broker.tx_dedup, broker.messages = snap["kv"], snap["tx_dedup"], snap["messages"]
            broker.dead_letters = snap["dead_letters"]
            broker.next_msg_id, broker.next_token, broker.seq = snap["next_msg_id"], snap["next_token"], snap["seq"]
        for rec in copy.deepcopy(wal_entries):
            op = rec["op"]
            if op == "COMMIT":
                broker.kv[rec["key"]] = (rec["value"], rec["version"])
                broker.tx_dedup[rec["tx_id"]] = {"version": rec["version"], "msg_id": rec["msg_id"], "expires_at": rec["expires_at"]}
                broker.next_msg_id = max(broker.next_msg_id, rec["msg_id"])
                broker.messages[rec["msg_id"]] = {
                    "msg_id": rec["msg_id"], "key": rec["key"], "payload": rec["payload"], "state": "pending",
                    "attempts": 0, "lease_token": 0, "lease_deadline": 0, "available_at": rec["available_at"], "ready_seq": rec["ready_seq"],
                }
            elif op == "CLAIM":
                m = broker.messages[rec["msg_id"]]
                m["state"], m["lease_token"], m["attempts"], m["lease_deadline"] = "leased", rec["token"], rec["attempts"], rec["deadline"]
                broker.next_token = max(broker.next_token, rec["token"])
                broker.inflight += 1
                broker.key_inflight[m["key"]] = broker.key_inflight.get(m["key"], 0) + 1
            elif op == "RENEW":
                broker.messages[rec["msg_id"]]["lease_deadline"] = rec["deadline"]
            elif op in ("ACK", "NACK_RETRY", "NACK_DLQ", "RECLAIM_RETRY", "RECLAIM_DLQ"):
                m = broker.messages[rec["msg_id"]]
                broker.inflight -= 1
                broker._dec_key_inflight(m["key"])
                if op == "ACK":
                    m["state"] = "acked"
                elif op in ("NACK_RETRY", "RECLAIM_RETRY"):
                    m["state"], m["available_at"], m["ready_seq"] = "pending", rec["available_at"], rec["ready_seq"]
                else:
                    m["state"] = "dead_letter"
                    ts = rec["dlq_time"] if op == "NACK_DLQ" else rec["deadline"]
                    broker.dead_letters.append((rec["msg_id"], m["key"], m["payload"], ts))
            elif op == "RESCHEDULE":
                m = broker.messages[rec["msg_id"]]
                m["available_at"], m["ready_seq"] = rec["available_at"], rec["ready_seq"]
            broker.wal.append(rec)
        for tx_id, drec in broker.tx_dedup.items():
            heapq.heappush(broker.dedup_exp, (drec["expires_at"], tx_id))
        for m in broker.messages.values():
            if m["state"] == "pending":
                heapq.heappush(broker.ready, (m["available_at"], m["ready_seq"], m["msg_id"]))
            elif m["state"] == "leased":
                heapq.heappush(broker.leases, (m["lease_deadline"], m["lease_token"], m["msg_id"]))
        return broker
'''

PATCHED_BROKER_SOURCE = '''import copy
import heapq


class TransactionalOutboxBroker:
    def __init__(
        self,
        lease_ms: int = 1000,
        max_attempts: int = 3,
        max_inflight: int = 4,
        max_inflight_per_key: int = 1,
        default_dedup_ttl_ms: int = 5000,
    ):
        self.lease_ms = lease_ms
        self.max_attempts = max_attempts
        self.max_inflight = max_inflight
        self.max_inflight_per_key = max_inflight_per_key
        self.default_dedup_ttl_ms = default_dedup_ttl_ms
        self.kv: dict[str, tuple[object, int]] = {}
        self.tx_dedup: dict[str, dict] = {}
        self.dedup_exp: list[tuple[int, str]] = []
        self.messages: dict[int, dict] = {}
        self.ready: list[tuple[int, int, int]] = []
        self.leases: list[tuple[int, int, int]] = []
        self.dead_letters: list[tuple[int, str, object, int]] = []
        self.inflight = 0
        self.key_inflight: dict[str, int] = {}
        self.next_msg_id = self.next_token = self.seq = 0
        self.snapshot: dict | None = None
        self.wal: list[dict] = []

    def _append_wal(self, rec: dict) -> None:
        self.wal.append(copy.deepcopy(rec))

    def _purge_dedup(self, now: int) -> None:
        while self.dedup_exp and self.dedup_exp[0][0] <= now:
            exp, tx_id = heapq.heappop(self.dedup_exp)
            rec = self.tx_dedup.get(tx_id)
            if rec is not None and rec["expires_at"] == exp:
                del self.tx_dedup[tx_id]

    def _push_ready(self, msg: dict, available_at: int) -> int:
        self.seq += 1
        msg["available_at"] = available_at
        msg["ready_seq"] = self.seq
        heapq.heappush(self.ready, (available_at, self.seq, msg["msg_id"]))
        return self.seq

    def _reclaim(self, now: int) -> None:
        while self.leases and self.leases[0][0] <= now:
            deadline, token, msg_id = heapq.heappop(self.leases)
            msg = self.messages.get(msg_id)
            if (
                not msg
                or msg["state"] != "leased"
                or msg["lease_token"] != token
                or msg["lease_deadline"] != deadline
            ):
                continue
            self.inflight -= 1
            key = msg["key"]
            self.key_inflight[key] = self.key_inflight.get(key, 0) - 1
            if self.key_inflight[key] == 0:
                del self.key_inflight[key]
            msg["lease_token"] = 0
            msg["lease_deadline"] = 0
            if msg["attempts"] >= self.max_attempts:
                msg["state"] = "dead_letter"
                self.dead_letters.append((msg_id, key, msg["payload"], deadline))
                self._append_wal({"op": "RECLAIM_DLQ", "msg_id": msg_id, "deadline": deadline})
            else:
                msg["state"] = "pending"
                rseq = self._push_ready(msg, now)
                self._append_wal({
                    "op": "RECLAIM_RETRY", "msg_id": msg_id,
                    "available_at": now, "ready_seq": rseq,
                })

    def commit_tx(
        self,
        tx_id: str,
        key: str,
        expected_version: int,
        new_value: object,
        outbox_payload: object,
        now: int,
        deliver_delay_ms: int = 0,
        dedup_ttl_ms: int | None = None,
    ) -> tuple[bool, str, int, int | None]:
        self._reclaim(now)
        self._purge_dedup(now)
        rec = self.tx_dedup.get(tx_id)
        if rec is not None:
            return (True, "dedup", rec["version"], rec["msg_id"])
        _, cur_ver = self.kv.get(key, (None, 0))
        if cur_ver != expected_version:
            return (False, "cas_mismatch", cur_ver, None)
        new_ver = cur_ver + 1
        self.kv[key] = (new_value, new_ver)
        ttl = self.default_dedup_ttl_ms if dedup_ttl_ms is None else dedup_ttl_ms
        expires_at = now + ttl
        self.next_msg_id += 1
        msg_id = self.next_msg_id
        self.tx_dedup[tx_id] = {"version": new_ver, "msg_id": msg_id, "expires_at": expires_at}
        heapq.heappush(self.dedup_exp, (expires_at, tx_id))
        avail = now + deliver_delay_ms
        msg = {
            "msg_id": msg_id, "key": key, "payload": outbox_payload,
            "state": "pending", "attempts": 0, "lease_token": 0,
            "lease_deadline": 0, "available_at": avail, "ready_seq": 0,
        }
        self.messages[msg_id] = msg
        rseq = self._push_ready(msg, avail)
        self._append_wal({
            "op": "COMMIT", "tx_id": tx_id, "key": key, "value": new_value,
            "version": new_ver, "msg_id": msg_id, "payload": outbox_payload,
            "available_at": avail, "ready_seq": rseq, "expires_at": expires_at,
        })
        return (True, "committed", new_ver, msg_id)

    def claim(self, now: int, key_filter: str | None = None) -> tuple[int, str, object, int, int] | None:
        self._reclaim(now)
        if self.inflight >= self.max_inflight:
            return None
        deferred: list[tuple[int, int, int]] = []
        claimed: tuple[int, str, object, int, int] | None = None
        while self.ready and self.ready[0][0] <= now:
            avail, rseq, msg_id = heapq.heappop(self.ready)
            msg = self.messages.get(msg_id)
            if (
                not msg
                or msg["state"] != "pending"
                or avail != msg["available_at"]
                or rseq != msg["ready_seq"]
            ):
                continue
            key = msg["key"]
            if (key_filter is not None and key != key_filter) or (
                self.key_inflight.get(key, 0) >= self.max_inflight_per_key
            ):
                deferred.append((avail, rseq, msg_id))
                continue
            self.next_token += 1
            token = self.next_token
            msg["state"] = "leased"
            msg["lease_token"] = token
            msg["attempts"] += 1
            msg["lease_deadline"] = now + self.lease_ms
            self.inflight += 1
            self.key_inflight[key] = self.key_inflight.get(key, 0) + 1
            heapq.heappush(self.leases, (msg["lease_deadline"], token, msg_id))
            self._append_wal({
                "op": "CLAIM", "msg_id": msg_id, "token": token,
                "attempts": msg["attempts"], "deadline": msg["lease_deadline"],
            })
            claimed = (msg_id, key, msg["payload"], token, msg["attempts"])
            break
        for item in deferred:
            heapq.heappush(self.ready, item)
        return claimed

    def renew(self, msg_id: int, token: int, now: int) -> bool:
        self._reclaim(now)
        msg = self.messages.get(msg_id)
        if not msg or msg["state"] != "leased" or msg["lease_token"] != token:
            return False
        msg["lease_deadline"] = now + self.lease_ms
        heapq.heappush(self.leases, (msg["lease_deadline"], token, msg_id))
        self._append_wal({"op": "RENEW", "msg_id": msg_id, "token": token, "deadline": msg["lease_deadline"]})
        return True

    def ack(self, msg_id: int, token: int, now: int) -> bool:
        self._reclaim(now)
        msg = self.messages.get(msg_id)
        if not msg or msg["state"] != "leased" or msg["lease_token"] != token:
            return False
        msg["state"] = "acked"
        msg["lease_token"] = 0
        msg["lease_deadline"] = 0
        self.inflight -= 1
        key = msg["key"]
        self.key_inflight[key] = self.key_inflight.get(key, 0) - 1
        if self.key_inflight[key] == 0:
            del self.key_inflight[key]
        self._append_wal({"op": "ACK", "msg_id": msg_id, "token": token})
        return True

    def nack(self, msg_id: int, token: int, now: int, retry_delay_ms: int = 0) -> bool:
        self._reclaim(now)
        msg = self.messages.get(msg_id)
        if not msg or msg["state"] != "leased" or msg["lease_token"] != token:
            return False
        self.inflight -= 1
        key = msg["key"]
        self.key_inflight[key] = self.key_inflight.get(key, 0) - 1
        if self.key_inflight[key] == 0:
            del self.key_inflight[key]
        msg["lease_token"] = 0
        msg["lease_deadline"] = 0
        if msg["attempts"] >= self.max_attempts:
            msg["state"] = "dead_letter"
            self.dead_letters.append((msg_id, key, msg["payload"], now))
            self._append_wal({"op": "NACK_DLQ", "msg_id": msg_id, "dlq_time": now})
        else:
            msg["state"] = "pending"
            rseq = self._push_ready(msg, now + retry_delay_ms)
            self._append_wal({
                "op": "NACK_RETRY", "msg_id": msg_id,
                "available_at": now + retry_delay_ms, "ready_seq": rseq,
            })
        return True

    def reschedule(self, msg_id: int, now: int, delay_ms: int) -> bool:
        self._reclaim(now)
        msg = self.messages.get(msg_id)
        if not msg or msg["state"] != "pending":
            return False
        rseq = self._push_ready(msg, now + delay_ms)
        self._append_wal({"op": "RESCHEDULE", "msg_id": msg_id, "available_at": now + delay_ms, "ready_seq": rseq})
        return True

    def get_kv(self, key: str) -> tuple[bool, object, int]:
        entry = self.kv.get(key)
        return (True, entry[0], entry[1]) if entry is not None else (False, None, 0)

    def get_message(self, msg_id: int, now: int) -> dict | None:
        self._reclaim(now)
        msg = self.messages.get(msg_id)
        if msg is None:
            return None
        return {
            "msg_id": msg["msg_id"], "key": msg["key"], "payload": copy.deepcopy(msg["payload"]),
            "state": msg["state"], "attempts": msg["attempts"], "lease_token": msg["lease_token"],
            "lease_deadline": msg["lease_deadline"], "available_at": msg["available_at"],
        }

    def get_stats(self, now: int) -> dict:
        self._reclaim(now)
        self._purge_dedup(now)
        return {
            "inflight": self.inflight,
            "key_inflight": dict(self.key_inflight),
            "pending": sum(1 for m in self.messages.values() if m["state"] == "pending"),
            "leased": sum(1 for m in self.messages.values() if m["state"] == "leased"),
            "acked": sum(1 for m in self.messages.values() if m["state"] == "acked"),
            "dead_letters": len(self.dead_letters),
            "dead_letter_entries": list(self.dead_letters),
            "active_dedup": len(self.tx_dedup),
        }

    def compact(self, now: int) -> dict:
        self._reclaim(now)
        self._purge_dedup(now)
        self.snapshot = copy.deepcopy({
            "kv": self.kv, "tx_dedup": self.tx_dedup, "messages": self.messages,
            "dead_letters": self.dead_letters, "next_msg_id": self.next_msg_id,
            "next_token": self.next_token, "seq": self.seq,
        })
        self.wal = []
        return copy.deepcopy(self.snapshot)

    def export_durable_state(self) -> tuple[dict | None, list[dict]]:
        return (copy.deepcopy(self.snapshot), copy.deepcopy(self.wal))

    @classmethod
    def recover(
        cls,
        snapshot: dict | None,
        wal_entries: list[dict],
        lease_ms: int = 1000,
        max_attempts: int = 3,
        max_inflight: int = 4,
        max_inflight_per_key: int = 1,
        default_dedup_ttl_ms: int = 5000,
    ) -> "TransactionalOutboxBroker":
        broker = cls(lease_ms, max_attempts, max_inflight, max_inflight_per_key, default_dedup_ttl_ms)
        if snapshot is not None:
            snap = copy.deepcopy(snapshot)
            broker.snapshot = copy.deepcopy(snapshot)
            broker.kv = snap["kv"]
            broker.tx_dedup = snap["tx_dedup"]
            broker.messages = snap["messages"]
            broker.dead_letters = snap["dead_letters"]
            broker.next_msg_id = snap["next_msg_id"]
            broker.next_token = snap["next_token"]
            broker.seq = snap["seq"]
        for rec in copy.deepcopy(wal_entries):
            op = rec["op"]
            if op == "COMMIT":
                broker.kv[rec["key"]] = (rec["value"], rec["version"])
                broker.tx_dedup[rec["tx_id"]] = {
                    "version": rec["version"], "msg_id": rec["msg_id"], "expires_at": rec["expires_at"],
                }
                broker.next_msg_id = max(broker.next_msg_id, rec["msg_id"])
                broker.seq = max(broker.seq, rec["ready_seq"])
                broker.messages[rec["msg_id"]] = {
                    "msg_id": rec["msg_id"], "key": rec["key"], "payload": rec["payload"],
                    "state": "pending", "attempts": 0, "lease_token": 0,
                    "lease_deadline": 0, "available_at": rec["available_at"], "ready_seq": rec["ready_seq"],
                }
            elif op == "CLAIM":
                m = broker.messages[rec["msg_id"]]
                m["state"], m["lease_token"], m["attempts"], m["lease_deadline"] = (
                    "leased", rec["token"], rec["attempts"], rec["deadline"]
                )
                broker.next_token = max(broker.next_token, rec["token"])
            elif op == "RENEW":
                broker.messages[rec["msg_id"]]["lease_deadline"] = rec["deadline"]
            elif op == "ACK":
                m = broker.messages[rec["msg_id"]]
                m["state"], m["lease_token"], m["lease_deadline"] = "acked", 0, 0
            elif op in ("NACK_RETRY", "RECLAIM_RETRY"):
                m = broker.messages[rec["msg_id"]]
                m["state"], m["lease_token"], m["lease_deadline"] = "pending", 0, 0
                m["available_at"], m["ready_seq"] = rec["available_at"], rec["ready_seq"]
                broker.seq = max(broker.seq, rec["ready_seq"])
            elif op == "NACK_DLQ":
                m = broker.messages[rec["msg_id"]]
                m["state"], m["lease_token"], m["lease_deadline"] = "dead_letter", 0, 0
                broker.dead_letters.append((rec["msg_id"], m["key"], m["payload"], rec["dlq_time"]))
            elif op == "RECLAIM_DLQ":
                m = broker.messages[rec["msg_id"]]
                m["state"], m["lease_token"], m["lease_deadline"] = "dead_letter", 0, 0
                broker.dead_letters.append((rec["msg_id"], m["key"], m["payload"], rec["deadline"]))
            elif op == "RESCHEDULE":
                m = broker.messages[rec["msg_id"]]
                m["available_at"], m["ready_seq"] = rec["available_at"], rec["ready_seq"]
                broker.seq = max(broker.seq, rec["ready_seq"])
            broker.wal.append(rec)
        for tx_id, drec in broker.tx_dedup.items():
            heapq.heappush(broker.dedup_exp, (drec["expires_at"], tx_id))
        broker.inflight = 0
        broker.key_inflight = {}
        for m in broker.messages.values():
            broker.seq = max(broker.seq, m["ready_seq"])
            if m["state"] == "pending":
                heapq.heappush(broker.ready, (m["available_at"], m["ready_seq"], m["msg_id"]))
            elif m["state"] == "leased":
                broker.inflight += 1
                broker.key_inflight[m["key"]] = broker.key_inflight.get(m["key"], 0) + 1
                heapq.heappush(broker.leases, (m["lease_deadline"], m["lease_token"], m["msg_id"]))
        return broker
'''


ALGO_REFERENCE_SOURCE = '''import heapq


def solve(
    a: list[int],
    d: list[int],
    u: list[int],
    lo: list[int],
    hi: list[int],
    L: list[int],
    R: list[int],
) -> int | None:
    """
    Exact O(n log n) Dual-Heap Slope Trick with hard box-constraint domain walls [dom_L, dom_R],
    arbitrary drift bounds L[i] <= x[i+1] - x[i] <= R[i] (may be negative/zero/positive),
    and asymmetric positive integer deviation weights (1 <= d[i], u[i] <= 5).
    """
    n = len(a)
    if n == 0:
        return 0
    if lo[0] > hi[0]:
        return None

    L_heap: list[tuple[int, int]] = []  # max-heap: (-raw_pos, mass), live iff raw_pos + shift_L > dom_L
    R_heap: list[tuple[int, int]] = []  # min-heap: (raw_pos, mass), live iff raw_pos + shift_R < dom_R
    shift_L = 0
    shift_R = 0
    dom_L = lo[0]
    dom_R = hi[0]
    min_val = 0

    def clean_L() -> None:
        if L_heap and (-L_heap[0][0] + shift_L) <= dom_L:
            L_heap.clear()

    def clean_R() -> None:
        if R_heap and (R_heap[0][0] + shift_R) >= dom_R:
            R_heap.clear()

    def add_abs_cost(ai: int, di: int, ui: int) -> None:
        nonlocal min_val
        if ai < dom_L:
            min_val += ui * (dom_L - ai)
            ai = dom_L
            di = 0
        elif ai > dom_R:
            min_val += di * (ai - dom_R)
            ai = dom_R
            ui = 0

        clean_L()
        clean_R()
        p_L = (-L_heap[0][0] + shift_L) if L_heap else dom_L
        p_R = (R_heap[0][0] + shift_R) if R_heap else dom_R

        if ai < p_L:
            if di + ui > 0 and ai > dom_L:
                heapq.heappush(L_heap, (-(ai - shift_L), di + ui))
            need = ui
            while need > 0 and L_heap:
                neg_raw, mass = L_heap[0]
                pos = -neg_raw + shift_L
                if pos <= dom_L:
                    L_heap.clear()
                    break
                if pos <= ai:
                    break
                heapq.heappop(L_heap)
                take = min(need, mass)
                min_val += take * (pos - ai)
                if pos < dom_R:
                    heapq.heappush(R_heap, (pos - shift_R, take))
                if mass > take:
                    heapq.heappush(L_heap, (neg_raw, mass - take))
                need -= take
            if need > 0:
                if ai > dom_L:
                    while need > 0:
                        neg_raw, mass = heapq.heappop(L_heap)
                        pos = -neg_raw + shift_L
                        take = min(need, mass)
                        if pos < dom_R:
                            heapq.heappush(R_heap, (pos - shift_R, take))
                        if mass > take:
                            heapq.heappush(L_heap, (neg_raw, mass - take))
                        need -= take
                elif dom_L < dom_R:
                    heapq.heappush(R_heap, (dom_L - shift_R, need))
        elif ai > p_R:
            if di + ui > 0 and ai < dom_R:
                heapq.heappush(R_heap, (ai - shift_R, di + ui))
            need = di
            while need > 0 and R_heap:
                raw, mass = R_heap[0]
                pos = raw + shift_R
                if pos >= dom_R:
                    R_heap.clear()
                    break
                if pos >= ai:
                    break
                heapq.heappop(R_heap)
                take = min(need, mass)
                min_val += take * (ai - pos)
                if pos > dom_L:
                    heapq.heappush(L_heap, (-(pos - shift_L), take))
                if mass > take:
                    heapq.heappush(R_heap, (raw, mass - take))
                need -= take
            if need > 0:
                if ai < dom_R:
                    while need > 0:
                        raw, mass = heapq.heappop(R_heap)
                        pos = raw + shift_R
                        take = min(need, mass)
                        if pos > dom_L:
                            heapq.heappush(L_heap, (-(pos - shift_L), take))
                        if mass > take:
                            heapq.heappush(R_heap, (raw, mass - take))
                        need -= take
                elif dom_L < dom_R:
                    heapq.heappush(L_heap, (-(dom_R - shift_L), need))
        else:
            if di > 0 and ai > dom_L:
                heapq.heappush(L_heap, (-(ai - shift_L), di))
            if ui > 0 and ai < dom_R:
                heapq.heappush(R_heap, (ai - shift_R, ui))

    add_abs_cost(a[0], d[0], u[0])
    for i in range(1, n):
        shift_L += L[i - 1]
        shift_R += R[i - 1]
        dom_L += L[i - 1]
        dom_R += R[i - 1]

        new_L = max(dom_L, lo[i])
        new_R = min(dom_R, hi[i])
        if new_L > new_R:
            return None

        if new_L > dom_L:
            dom_L = new_L
            clipped_mass = 0
            while R_heap and (R_heap[0][0] + shift_R) < dom_L:
                raw, mass = heapq.heappop(R_heap)
                min_val += mass * (dom_L - (raw + shift_R))
                clipped_mass += mass
            if clipped_mass > 0 and dom_L < dom_R:
                heapq.heappush(R_heap, (dom_L - shift_R, clipped_mass))
            clean_L()
            clean_R()

        if new_R < dom_R:
            dom_R = new_R
            clipped_mass = 0
            while L_heap and (-L_heap[0][0] + shift_L) > dom_R:
                neg_raw, mass = heapq.heappop(L_heap)
                min_val += mass * ((-neg_raw + shift_L) - dom_R)
                clipped_mass += mass
            if clipped_mass > 0 and dom_L < dom_R:
                heapq.heappush(L_heap, (-(dom_R - shift_L), clipped_mass))
            clean_L()
            clean_R()

        add_abs_cost(a[i], d[i], u[i])

    return min_val
'''


ALGO_NAIVE_GREEDY_SOURCE = '''def solve(
    a: list[int],
    d: list[int],
    u: list[int],
    lo: list[int],
    hi: list[int],
    L: list[int],
    R: list[int],
) -> int | None:
    """Backward-pruned forward myopic greedy described in the f3_algo_1 prompt."""
    n = len(a)
    if n == 0:
        return 0
    lo2 = list(lo)
    hi2 = list(hi)
    for i in range(n - 2, -1, -1):
        lo2[i] = max(lo2[i], lo2[i + 1] - R[i])
        hi2[i] = min(hi2[i], hi2[i + 1] - L[i])
        if lo2[i] > hi2[i]:
            return None
    if lo2[0] > hi2[0]:
        return None
    x = min(max(a[0], lo2[0]), hi2[0])
    total = d[0] * max(0, a[0] - x) + u[0] * max(0, x - a[0])
    for i in range(1, n):
        A = max(lo2[i], x + L[i - 1])
        B = min(hi2[i], x + R[i - 1])
        if A > B:
            return None
        x = min(max(a[i], A), B)
        total += d[i] * max(0, a[i] - x) + u[i] * max(0, x - a[i])
    return total
'''


def brute_oracle(
    a: list[int],
    d: list[int],
    u: list[int],
    lo: list[int],
    hi: list[int],
    L: list[int],
    R: list[int],
) -> int | None:
    """Exact discrete DP oracle for small-domain instances."""
    n = len(a)
    if n == 0:
        return 0
    if lo[0] > hi[0]:
        return None
    dp = {
        x: (d[0] * (a[0] - x) if x < a[0] else u[0] * (x - a[0]))
        for x in range(lo[0], hi[0] + 1)
    }
    for i in range(1, n):
        ndp: dict[int, int] = {}
        for x in range(lo[i], hi[i] + 1):
            y_lo = x - R[i - 1]
            y_hi = x - L[i - 1]
            best = None
            for y, val in dp.items():
                if y_lo <= y <= y_hi and (best is None or val < best):
                    best = val
            if best is not None:
                c = d[i] * (a[i] - x) if x < a[i] else u[i] * (x - a[i])
                ndp[x] = best + c
        dp = ndp
        if not dp:
            return None
    return min(dp.values())


# Execute reference sources into module namespace for direct import convenience
_ns_broker: dict = {}
exec(PATCHED_BROKER_SOURCE, _ns_broker)
TransactionalOutboxBroker = _ns_broker["TransactionalOutboxBroker"]

_ns_algo: dict = {}
exec(ALGO_REFERENCE_SOURCE, _ns_algo)
solve = _ns_algo["solve"]

_ns_greedy: dict = {}
exec(ALGO_NAIVE_GREEDY_SOURCE, _ns_greedy)
naive_greedy = _ns_greedy["solve"]


if __name__ == "__main__":
    print(f"BUGGY_BROKER_SOURCE lines   : {len(BUGGY_BROKER_SOURCE.splitlines())}")
    print(f"PATCHED_BROKER_SOURCE lines : {len(PATCHED_BROKER_SOURCE.splitlines())}")
    print(f"ALGO_REFERENCE_SOURCE lines : {len(ALGO_REFERENCE_SOURCE.splitlines())}")
