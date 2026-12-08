#!/usr/bin/env python3
"""Deterministic task assembler for CoT-Lang-Bench v5 Pilot & Formal suites.

Pilot (`--suite pilot`, default):
  Reads:
    - benchmarks/pilot_tasks_math.json
    - benchmarks/pilot_tasks_code.json
    - benchmarks/pilot_tasks_audit.json
  Writes:
    - benchmarks/tasks_v5_pilot.json (9 tasks)

Formal (`--suite formal`):
  Reads:
    - benchmarks/formal/formal_tasks_math_a.json
    - benchmarks/formal/formal_tasks_math_b.json
    - benchmarks/formal/formal_tasks_code_a.json
    - benchmarks/formal/formal_tasks_code_b.json
    - benchmarks/formal/formal_tasks_audit_a.json
    - benchmarks/formal/formal_tasks_audit_b.json
  Validates schema including `density_group` in {"symbol_dense", "cjk_dense"},
  enforces total=24 (math=8, code=8, audit=8; cjk_dense=12, symbol_dense=12),
  enforces zero ID overlap with Pilot IDs, sorts deterministically by
  `(track_order, id)`, and writes `benchmarks/tasks_v5_formal.json`.

All (`--suite all`):
  Assembles both Pilot and Formal manifests.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
TRACK_ORDER = ("math", "code", "audit")
VALID_TRACKS = set(TRACK_ORDER)
VALID_FORMATS = {"json", "python", "multifile_patch"}
VALID_DENSITY_GROUPS = {"symbol_dense", "cjk_dense"}
REQUIRED_FIELDS = ("id", "track", "subtype", "difficulty", "title", "prompt", "expected_format")

FORMAL_SHARDS: tuple[tuple[str, str], ...] = (
    ("math", "math_a"),
    ("math", "math_b"),
    ("code", "code_a"),
    ("code", "code_b"),
    ("audit", "audit_a"),
    ("audit", "audit_b"),
)
EXPECTED_FORMAL_TOTAL = 24
EXPECTED_FORMAL_PER_TRACK = {"math": 8, "code": 8, "audit": 8}
EXPECTED_FORMAL_PER_DENSITY = {"cjk_dense": 12, "symbol_dense": 12}


def validate_task(
    task: Any,
    expected_track: str | None = None,
    source_label: str = "",
    require_density_group: bool = False,
) -> dict[str, Any]:
    if not isinstance(task, dict):
        raise ValueError(f"{source_label}: task entry must be a JSON object, got {type(task).__name__}")
    for key in REQUIRED_FIELDS:
        if key not in task:
            raise ValueError(f"{source_label}: task {task.get('id')!r} missing required field {key!r}")
        val = task[key]
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"{source_label}: task {task.get('id')!r} field {key!r} must be a non-empty string")
    if task["track"] not in VALID_TRACKS:
        raise ValueError(
            f"{source_label}: task {task['id']!r} has invalid track {task['track']!r}; allowed: {sorted(VALID_TRACKS)}"
        )
    if expected_track is not None and task["track"] != expected_track:
        raise ValueError(
            f"{source_label}: task {task['id']!r} has track {task['track']!r}, expected {expected_track!r}"
        )
    if task["expected_format"] not in VALID_FORMATS:
        raise ValueError(
            f"{source_label}: task {task['id']!r} has invalid expected_format {task['expected_format']!r}; "
            f"allowed: {sorted(VALID_FORMATS)}"
        )
    if require_density_group or "density_group" in task:
        dg = task.get("density_group")
        if not isinstance(dg, str) or dg not in VALID_DENSITY_GROUPS:
            raise ValueError(
                f"{source_label}: task {task['id']!r} has invalid or missing density_group {dg!r}; "
                f"allowed: {sorted(VALID_DENSITY_GROUPS)}"
            )
    return task


def _load_pilot_ids(bench_dir: Path) -> set[str]:
    """Collect all Pilot task IDs from tasks_v5_pilot.json and pilot_tasks_*.json for isolation check."""
    pilot_ids: set[str] = set()
    manifest = bench_dir / "tasks_v5_pilot.json"
    if manifest.exists():
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    pilot_ids.add(entry["id"])
    for trk in TRACK_ORDER:
        src = bench_dir / f"pilot_tasks_{trk}.json"
        if src.exists():
            raw = json.loads(src.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for entry in raw:
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                        pilot_ids.add(entry["id"])
    return pilot_ids


def assemble_pilot_tasks(
    bench_dir: Path | str = BENCH_DIR,
    output_path: Path | str | None = None,
    write: bool = True,
) -> list[dict[str, Any]]:
    bdir = Path(bench_dir)
    out_p = Path(output_path) if output_path is not None else (bdir / "tasks_v5_pilot.json")

    assembled: list[dict[str, Any]] = []
    seen_ids: dict[str, str] = {}

    for trk in TRACK_ORDER:
        src = bdir / f"pilot_tasks_{trk}.json"
        if not src.exists():
            raise FileNotFoundError(f"Missing track pilot file: {src}")
        raw = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(raw, list) or not raw:
            raise ValueError(f"{src.name} must contain a non-empty JSON list of task dicts")
        for idx, entry in enumerate(raw):
            t = validate_task(entry, expected_track=trk, source_label=f"{src.name}[{idx}]")
            tid = t["id"]
            if tid in seen_ids:
                raise ValueError(f"Duplicate task id {tid!r} in {src.name} (already defined in {seen_ids[tid]})")
            seen_ids[tid] = src.name
            assembled.append(t)

    track_rank = {trk: i for i, trk in enumerate(TRACK_ORDER)}
    assembled.sort(key=lambda t: (track_rank[t["track"]], t["id"]))

    if write:
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(assembled, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return assembled


def assemble_formal_tasks(
    bench_dir: Path | str = BENCH_DIR,
    output_path: Path | str | None = None,
    write: bool = True,
    pilot_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    bdir = Path(bench_dir)
    formal_dir = bdir / "formal"
    out_p = Path(output_path) if output_path is not None else (bdir / "tasks_v5_formal.json")
    forbidden_pilot_ids = _load_pilot_ids(bdir) if pilot_ids is None else set(pilot_ids)

    assembled: list[dict[str, Any]] = []
    seen_ids: dict[str, str] = {}

    for trk, shard in FORMAL_SHARDS:
        src = formal_dir / f"formal_tasks_{shard}.json"
        if not src.exists():
            raise FileNotFoundError(f"Missing formal shard file: {src}")
        raw = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(raw, list) or not raw:
            raise ValueError(f"{src.name} must contain a non-empty JSON list of task dicts")
        for idx, entry in enumerate(raw):
            t = validate_task(
                entry,
                expected_track=trk,
                source_label=f"{src.name}[{idx}]",
                require_density_group=True,
            )
            tid = t["id"]
            if tid in seen_ids:
                raise ValueError(f"Duplicate task id {tid!r} in {src.name} (already defined in {seen_ids[tid]})")
            if tid in forbidden_pilot_ids:
                raise ValueError(
                    f"Pilot-to-Formal isolation violation: formal task id {tid!r} in {src.name} "
                    f"overlaps with Pilot task IDs"
                )
            seen_ids[tid] = src.name
            assembled.append(t)

    if len(assembled) != EXPECTED_FORMAL_TOTAL:
        raise ValueError(
            f"Formal task count mismatch: expected total={EXPECTED_FORMAL_TOTAL}, got {len(assembled)}"
        )

    track_counts = Counter(t["track"] for t in assembled)
    for trk, exp_cnt in EXPECTED_FORMAL_PER_TRACK.items():
        if track_counts.get(trk, 0) != exp_cnt:
            raise ValueError(
                f"Formal track count mismatch for {trk!r}: expected {exp_cnt}, got {track_counts.get(trk, 0)} "
                f"(all={dict(track_counts)})"
            )

    density_counts = Counter(t["density_group"] for t in assembled)
    for dg, exp_cnt in EXPECTED_FORMAL_PER_DENSITY.items():
        if density_counts.get(dg, 0) != exp_cnt:
            raise ValueError(
                f"Formal density_group count mismatch for {dg!r}: expected {exp_cnt}, got {density_counts.get(dg, 0)} "
                f"(all={dict(density_counts)})"
            )

    track_rank = {trk: i for i, trk in enumerate(TRACK_ORDER)}
    assembled.sort(key=lambda t: (track_rank[t["track"]], t["id"]))

    if write:
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(assembled, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return assembled


def run_self_test() -> int:
    print("=== CoT-Lang-Bench v5 Task Assembler Self-Test ===", flush=True)
    with tempfile.TemporaryDirectory(prefix="v5_assemble_test_") as td:
        tdir = Path(td)
        # 1. Pilot assembly & deterministic ordering
        samples = {
            "math": [
                {"id": "v5_math_02", "track": "math", "subtype": "nt", "difficulty": "frontier", "title": "M2", "prompt": "P2", "expected_format": "json"},
                {"id": "v5_math_01", "track": "math", "subtype": "comb", "difficulty": "frontier", "title": "M1", "prompt": "P1", "expected_format": "json"},
            ],
            "code": [
                {"id": "v5_code_01", "track": "code", "subtype": "algo", "difficulty": "frontier", "title": "C1", "prompt": "P3", "expected_format": "python"},
                {"id": "v5_code_03", "track": "code", "subtype": "swe", "difficulty": "frontier", "title": "C3", "prompt": "P4", "expected_format": "multifile_patch"},
            ],
            "audit": [
                {"id": "v5_audit_01", "track": "audit", "subtype": "contract", "difficulty": "frontier", "title": "A1", "prompt": "P5", "expected_format": "json"},
            ],
        }
        for trk, items in samples.items():
            (tdir / f"pilot_tasks_{trk}.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")

        out_p = tdir / "tasks_v5_pilot.json"
        tasks = assemble_pilot_tasks(tdir, out_p, write=True)
        assert [t["id"] for t in tasks] == ["v5_math_01", "v5_math_02", "v5_code_01", "v5_code_03", "v5_audit_01"]
        assert json.loads(out_p.read_text(encoding="utf-8")) == tasks
        print("[PASS 1/5] Pilot valid assembly & deterministic (track, id) ordering OK", flush=True)

        # 2. Pilot duplicate ID rejection
        bad_audit = list(samples["audit"]) + [dict(samples["math"][0], track="audit")]
        (tdir / "pilot_tasks_audit.json").write_text(json.dumps(bad_audit, ensure_ascii=False), encoding="utf-8")
        try:
            assemble_pilot_tasks(tdir, out_p, write=False)
            raise AssertionError("Duplicate ID was not rejected!")
        except ValueError as exc:
            assert "Duplicate task id" in str(exc)
        # Restore clean pilot audit file
        (tdir / "pilot_tasks_audit.json").write_text(json.dumps(samples["audit"], ensure_ascii=False), encoding="utf-8")
        print("[PASS 2/5] Pilot duplicate ID & schema validation rejection OK", flush=True)

        # 3. Formal 6-shard assembly (24 tasks: 8/8/8, 12 symbol_dense / 12 cjk_dense)
        fdir = tdir / "formal"
        fdir.mkdir(parents=True, exist_ok=True)
        formal_shards_data = {
            "math_a": [
                {"id": f"v5_math_{i:02d}", "track": "math", "subtype": "alg", "density_group": "symbol_dense", "difficulty": "frontier", "title": f"FM{i}", "prompt": f"PM{i}", "expected_format": "json"}
                for i in (7, 4, 6, 5)
            ],
            "math_b": [
                {"id": f"v5_math_{i:02d}", "track": "math", "subtype": "nt", "density_group": "symbol_dense", "difficulty": "frontier", "title": f"FM{i}", "prompt": f"PM{i}", "expected_format": "json"}
                for i in (11, 8, 10, 9)
            ],
            "code_a": [
                {"id": f"v5_code_{i:02d}", "track": "code", "subtype": "algo", "density_group": "symbol_dense", "difficulty": "frontier", "title": f"FC{i}", "prompt": f"PC{i}", "expected_format": "python"}
                for i in (4, 5, 6, 7)
            ],
            "code_b": [
                {"id": f"v5_code_{i:02d}", "track": "code", "subtype": "swe", "density_group": "cjk_dense", "difficulty": "frontier", "title": f"FC{i}", "prompt": f"PC{i}", "expected_format": "multifile_patch"}
                for i in (8, 9, 10, 11)
            ],
            "audit_a": [
                {"id": f"v5_audit_{i:02d}", "track": "audit", "subtype": "fin", "density_group": "cjk_dense", "difficulty": "frontier", "title": f"FA{i}", "prompt": f"PA{i}", "expected_format": "json"}
                for i in (4, 5, 6, 7)
            ],
            "audit_b": [
                {"id": f"v5_audit_{i:02d}", "track": "audit", "subtype": "reg", "density_group": "cjk_dense", "difficulty": "frontier", "title": f"FA{i}", "prompt": f"PA{i}", "expected_format": "json"}
                for i in (8, 9, 10, 11)
            ],
        }
        for shard, items in formal_shards_data.items():
            (fdir / f"formal_tasks_{shard}.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")

        out_f = tdir / "tasks_v5_formal.json"
        ftasks = assemble_formal_tasks(tdir, out_f, write=True)
        assert len(ftasks) == 24
        expected_ids = (
            [f"v5_math_{i:02d}" for i in range(4, 12)]
            + [f"v5_code_{i:02d}" for i in range(4, 12)]
            + [f"v5_audit_{i:02d}" for i in range(4, 12)]
        )
        assert [t["id"] for t in ftasks] == expected_ids
        assert sum(1 for t in ftasks if t["density_group"] == "symbol_dense") == 12
        assert sum(1 for t in ftasks if t["density_group"] == "cjk_dense") == 12
        assert json.loads(out_f.read_text(encoding="utf-8")) == ftasks
        print("[PASS 3/5] Formal 24-task balanced assembly (8/8/8, 12/12 density) & sorting OK", flush=True)

        # 4. Formal density_group validation & balance rejection
        bad_code_b = [dict(x) for x in formal_shards_data["code_b"]]
        bad_code_b[0]["density_group"] = "symbol_dense"
        (fdir / "formal_tasks_code_b.json").write_text(json.dumps(bad_code_b, ensure_ascii=False), encoding="utf-8")
        try:
            assemble_formal_tasks(tdir, out_f, write=False)
            raise AssertionError("Unbalanced density_group (13/11) was not rejected!")
        except ValueError as exc:
            assert "density_group count mismatch" in str(exc)

        bad_code_b[0]["density_group"] = "invalid_group"
        (fdir / "formal_tasks_code_b.json").write_text(json.dumps(bad_code_b, ensure_ascii=False), encoding="utf-8")
        try:
            assemble_formal_tasks(tdir, out_f, write=False)
            raise AssertionError("Invalid density_group value was not rejected!")
        except ValueError as exc:
            assert "density_group" in str(exc)
        (fdir / "formal_tasks_code_b.json").write_text(
            json.dumps(formal_shards_data["code_b"], ensure_ascii=False), encoding="utf-8"
        )
        print("[PASS 4/5] Formal density_group schema & 12/12 balance enforcement OK", flush=True)

        # 5. Pilot-to-Formal ID overlap rejection
        overlap_math_a = [dict(x) for x in formal_shards_data["math_a"]]
        overlap_math_a[0]["id"] = "v5_math_01"
        (fdir / "formal_tasks_math_a.json").write_text(json.dumps(overlap_math_a, ensure_ascii=False), encoding="utf-8")
        try:
            assemble_formal_tasks(tdir, out_f, write=False)
            raise AssertionError("Pilot ID overlap in formal shard was not rejected!")
        except ValueError as exc:
            assert "isolation violation" in str(exc)
        print("[PASS 5/5] Pilot-to-Formal zero ID overlap enforcement OK", flush=True)

    print("=== ALL 5/5 ASSEMBLER SELF-TESTS PASSED ===", flush=True)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble CoT-Lang-Bench v5 Pilot & Formal task manifests")
    parser.add_argument(
        "--suite",
        choices=("pilot", "formal", "all"),
        default="pilot",
        help="Which suite to assemble: pilot (default), formal (24 tasks), or all",
    )
    parser.add_argument("--bench-dir", default=str(BENCH_DIR), help="Directory containing pilot_tasks_*.json and formal/")
    parser.add_argument("--output", default="", help="Output JSON path (only for --suite pilot or --suite formal)")
    parser.add_argument("--check", action="store_true", help="Validate without writing output file(s)")
    parser.add_argument("--self-test", action="store_true", help="Run offline assembler self-test")
    args = parser.parse_args()

    if args.self_test:
        sys.exit(run_self_test())

    if args.suite == "all" and args.output:
        parser.error("--output cannot be combined with --suite all (which writes both pilot and formal manifests)")

    bdir = Path(args.bench_dir)
    if args.suite in ("pilot", "all"):
        out_p = Path(args.output) if (args.output and args.suite == "pilot") else (bdir / "tasks_v5_pilot.json")
        tasks = assemble_pilot_tasks(bdir, out_p, write=not args.check)
        by_track = {trk: sum(1 for t in tasks if t["track"] == trk) for trk in TRACK_ORDER}
        action = "Validated" if args.check else f"Wrote {out_p}"
        print(f"[assemble:pilot] {action}: total={len(tasks)} ({by_track})", flush=True)

    if args.suite in ("formal", "all"):
        out_f = Path(args.output) if (args.output and args.suite == "formal") else (bdir / "tasks_v5_formal.json")
        ftasks = assemble_formal_tasks(bdir, out_f, write=not args.check)
        by_track = {trk: sum(1 for t in ftasks if t["track"] == trk) for trk in TRACK_ORDER}
        by_density = {dg: sum(1 for t in ftasks if t["density_group"] == dg) for dg in sorted(VALID_DENSITY_GROUPS)}
        action = "Validated" if args.check else f"Wrote {out_f}"
        print(f"[assemble:formal] {action}: total={len(ftasks)} ({by_track}, density={by_density})", flush=True)


if __name__ == "__main__":
    main()
