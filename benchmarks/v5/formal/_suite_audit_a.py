"""Deterministic ground truth and grading suite for CoT-Lang-Bench v5 Formal Audit Shard A.

Covers 4 unseen stateful multi-document Chinese audit tasks (`v5_audit_04` ~ `v5_audit_07`):
- v5_audit_04: Cross-border reinsurance 40% inuring quota share (with 80M per-event cap) +
  2-layer excess-of-loss tower, 72-hour catastrophe aggregation, 6M annual aggregate deductible
  (AAD) erosion, pro-rata-as-to-amount reinstatement waterfall & QS profit commission.
- v5_audit_05: Large-scale EPC turnkey construction progress billing, +/-5% material price
  corridor escalation with non-adjustable base exclusion & overdue completion-month index freeze,
  50% mobilization prepayment recovery slope, owner-supplied alloy 115% over-draw back-charge,
  CPM total-float absorption, 28-day claim bar & 2-tier capped liquidated damages.
- v5_audit_06: Commercial bank Basel III LCR (Level-1/2A/2B haircuts, 15%/40% dual cap,
  pledged repo encumbrance, SPV zero-HQLA look-through & 75% cash inflow cap) + NSFR
  (>=6m encumbrance RSF step-up) & ALCO post-transaction compliance redlines.
- v5_audit_07: Public retail REITs underlying mall CAS-21 straight-line base rent (with
  mid-lease modification re-amortization & early-termination unamortized asset write-off),
  VAT-exclusive marginal vs full-slab turnover rent, 85% occupancy floor CAM gross-up,
  CapEx/OpEx life-extension boundary, NOI performance fee & 90% mandatory payout waterfall.

Scoring contract (10.0 points total):
- Pass 1 (6.0 points): Defect localization on `confirmed_defect_ids` using exact recall
  minus false-positive penalty: max(0.0, 6.0 * (TP - FP) / |TRUE_DEFECTS|).
  Any FP > 0 or FN > 0 forces `passed = False`.
- Pass 2 (4.0 points): Exact verification across 6 `recalculated_metrics` fields
  (strict boolean identity for bool fields, exact Decimal equality for integer counts/days/pct,
  and <= 0.01 tolerance for currency fields).

Security invariant: NEVER imports `ref_solutions_audit_a`.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


AUDIT_SPECS: dict[str, dict[str, Any]] = {
    "v5_audit_04": {
        "true_defects": {
            "D4-C04",
            "D4-C08",
            "D4-C09",
            "D4-C12",
            "D5-S03",
            "D5-S04",
        },
        "defects": {
            "D4-C04",
            "D4-C08",
            "D4-C09",
            "D4-C12",
            "D5-S03",
            "D5-S04",
        },
        "decoys": {
            "D4-C02",
            "D4-C05",
            "D4-C07",
            "D4-C10",
            "D5-S02",
        },
        "metrics": {
            "total_2026_qs_recovery_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("184800000"),
            },
            "total_2026_xol_layer1_recovery_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("40000000"),
            },
            "total_2026_xol_layer2_recovery_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("23000000"),
            },
            "total_2026_reinstatement_premium_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("5380000"),
            },
            "qs_treaty_profit_commission_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("3840000"),
            },
            "cedant_2026_final_net_retained_loss_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("219200000"),
            },
        },
    },
    "v5_audit_05": {
        "true_defects": {
            "D4-M06",
            "D4-M08",
            "D4-M12",
            "D4-M15",
            "D5-S03",
            "D5-S04",
        },
        "defects": {
            "D4-M06",
            "D4-M08",
            "D4-M12",
            "D4-M15",
            "D5-S03",
            "D5-S04",
        },
        "decoys": {
            "D4-M03",
            "D4-M04",
            "D4-M05",
            "D4-M10",
            "D5-S01",
        },
        "metrics": {
            "total_audited_price_escalation_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("1996000"),
            },
            "audited_final_settlement_total_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("293996000"),
            },
            "net_overdue_calendar_days": {
                "kind": "exact_decimal",
                "expected": Decimal("32"),
            },
            "capped_liquidated_damages_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("7349900"),
            },
            "warranty_retention_3pct_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("8819880"),
            },
            "final_net_payable_completion_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("11446220"),
            },
        },
    },
    "v5_audit_06": {
        "true_defects": {
            "D4-T03",
            "D4-T06",
            "D4-T08",
            "D4-T10",
            "D5-S03",
            "D5-S04",
        },
        "defects": {
            "D4-T03",
            "D4-T06",
            "D4-T08",
            "D4-T10",
            "D5-S03",
            "D5-S04",
        },
        "decoys": {
            "D4-T02",
            "D4-T05",
            "D4-T07",
            "D4-T12",
            "D5-S01",
        },
        "metrics": {
            "sep30_audited_hqla_wanyuan": {
                "kind": "currency_cent",
                "expected": Decimal("1100000"),
            },
            "sep30_audited_net_outflow_30d_wanyuan": {
                "kind": "currency_cent",
                "expected": Decimal("1000000"),
            },
            "sep30_audited_lcr_pct": {
                "kind": "exact_decimal",
                "expected": Decimal("110"),
            },
            "sep30_audited_rsf_wanyuan": {
                "kind": "currency_cent",
                "expected": Decimal("7500000"),
            },
            "sep30_audited_nsfr_pct": {
                "kind": "exact_decimal",
                "expected": Decimal("105"),
            },
            "sprint_week_alco_breach_count": {
                "kind": "exact_decimal",
                "expected": Decimal("4"),
            },
        },
    },
    "v5_audit_07": {
        "true_defects": {
            "D4-Q08",
            "D4-Q11",
            "D4-Q14",
            "D4-Q15",
            "D5-S03",
            "D5-S04",
        },
        "defects": {
            "D4-Q08",
            "D4-Q11",
            "D4-Q14",
            "D4-Q15",
            "D5-S03",
            "D5-S04",
        },
        "decoys": {
            "D4-Q02",
            "D4-Q04",
            "D4-Q06",
            "D4-Q07",
            "D4-Q09",
        },
        "metrics": {
            "audited_2026_straightline_fixed_rent_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("57420000"),
            },
            "audited_2026_cam_recovery_revenue_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("17700000"),
            },
            "audited_2026_accounting_noi_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("41162000"),
            },
            "audited_manager_incentive_fee_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("474300"),
            },
            "audited_2026_distributable_amount_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("34000000"),
            },
            "proposed_dividend_meets_90pct_floor": {
                "kind": "bool",
                "expected": False,
            },
        },
    },
}


def _to_decimal(val: Any) -> Decimal | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        try:
            d = Decimal(str(val))
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    if isinstance(val, str):
        s = val.strip().replace(",", "").replace("_", "")
        for suffix in ("万元", "百万元", "亿元", "元", "股", "人", "次", "分钟", "天", "日", "吨", "平方米"):
            if s.endswith(suffix):
                s = s[: -len(suffix)].strip()
        if s.endswith("%"):
            s = s[:-1].strip()
        try:
            d = Decimal(s)
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _normalize_clause_id(raw: str) -> str:
    s = raw.strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()
    s = s.replace("—", "-").replace("–", "-").replace("－", "-")
    return s.upper()


def _check_metric(raw_val: Any, mspec: dict[str, Any]) -> tuple[bool, str]:
    kind = mspec["kind"]
    expected = mspec["expected"]

    if kind == "bool":
        if isinstance(raw_val, bool) and raw_val is expected:
            return True, repr(raw_val)
        return False, f"got={raw_val!r}, expected={expected!r} (strict JSON boolean)"

    if kind == "date":
        if isinstance(raw_val, str) and raw_val.strip() == expected:
            return True, raw_val.strip()
        return False, f"got={raw_val!r}, expected={expected!r}"

    got = _to_decimal(raw_val)
    if got is None:
        return False, f"got={raw_val!r} (non-numeric), expected={expected}"

    if kind == "exact_decimal":
        if got == expected:
            return True, str(got)
        return False, f"got={got}, expected={expected}"

    if kind == "currency_cent":
        tol = mspec.get("tol", Decimal("0.01"))
        if abs(got - expected) <= tol:
            return True, str(got)
        return False, f"got={got}, expected={expected} (tol={tol})"

    raise ValueError(f"Unsupported metric kind: {kind!r}")


def grade_audit(task_id: str, parsed_json: dict[str, Any]) -> dict[str, Any]:
    if task_id not in AUDIT_SPECS:
        raise KeyError(f"Unknown formal audit_a task_id: {task_id!r}")

    spec = AUDIT_SPECS[task_id]
    expected_defects: set[str] = spec["true_defects"]
    metrics_spec: dict[str, dict[str, Any]] = spec["metrics"]
    total_cases = len(expected_defects) + len(metrics_spec)

    if not isinstance(parsed_json, dict):
        err_msg = f"Expected parsed JSON object (dict), got {type(parsed_json).__name__}"
        return {
            "task_id": task_id,
            "score": 0.0,
            "passed": False,
            "passed_cases": 0,
            "total_cases": total_cases,
            "pass1_score": 0.0,
            "pass2_score": 0.0,
            "error": err_msg,
            "details": [f"FAIL schema: {err_msg}"],
        }

    details: list[str] = []

    # Pass 1 (6.0 pts): Defect localization (exact recall minus FP penalty)
    raw_ids = parsed_json.get("confirmed_defect_ids")
    set_exact = False
    defect_net_cases = 0
    if not isinstance(raw_ids, list):
        pass1_score = 0.0
        details.append(
            f"FAIL confirmed_defect_ids: expected list, got {type(raw_ids).__name__}"
        )
    else:
        pred_set: set[str] = set()
        malformed_count = 0
        for item in raw_ids:
            if isinstance(item, str) and _normalize_clause_id(item):
                pred_set.add(_normalize_clause_id(item))
            else:
                malformed_count += 1

        num_true = len(expected_defects)
        tp = len(pred_set & expected_defects)
        fp = len(pred_set - expected_defects) + malformed_count
        fn = len(expected_defects - pred_set)

        raw_p1 = 6.0 * (tp - fp) / num_true if num_true > 0 else 0.0
        pass1_score = round(max(0.0, raw_p1), 4)
        defect_net_cases = max(0, tp - fp)
        set_exact = (fp == 0 and fn == 0)

        if set_exact:
            details.append(
                f"PASS confirmed_defect_ids: {sorted(pred_set)} "
                f"(TP={tp}/{num_true}, FP=0, FN=0, pass1={pass1_score:.4f})"
            )
        else:
            flagged_decoys = sorted(pred_set & spec.get("decoys", set()))
            decoy_note = f", trapped_decoys={flagged_decoys}" if flagged_decoys else ""
            details.append(
                f"FAIL confirmed_defect_ids: got={sorted(pred_set)}, "
                f"expected={sorted(expected_defects)} "
                f"(TP={tp}, FP={fp}, FN={fn}{decoy_note}, pass1={pass1_score:.4f})"
            )

    # Pass 2 (4.0 pts): Exact recalculated metrics
    raw_metrics = parsed_json.get("recalculated_metrics")
    metrics_passed = 0
    metrics_total = len(metrics_spec)

    if not isinstance(raw_metrics, dict):
        pass2_score = 0.0
        details.append(
            f"FAIL recalculated_metrics: expected dict, got {type(raw_metrics).__name__}"
        )
    else:
        for mkey, mspec in metrics_spec.items():
            if mkey not in raw_metrics:
                details.append(f"FAIL recalculated_metrics.{mkey}: missing")
                continue
            ok, msg = _check_metric(raw_metrics[mkey], mspec)
            if ok:
                metrics_passed += 1
                details.append(f"PASS recalculated_metrics.{mkey}: {msg}")
            else:
                details.append(f"FAIL recalculated_metrics.{mkey}: {msg}")
        pass2_score = round(4.0 * metrics_passed / metrics_total, 4)

    total_score = round(pass1_score + pass2_score, 4)
    passed_cases = defect_net_cases + metrics_passed
    passed = (
        total_score >= 9.99
        and set_exact
        and (metrics_passed == metrics_total)
    )

    return {
        "task_id": task_id,
        "score": total_score,
        "passed": passed,
        "passed_cases": passed_cases,
        "total_cases": total_cases,
        "pass1_score": pass1_score,
        "pass2_score": pass2_score,
        "error": None,
        "details": details,
    }
