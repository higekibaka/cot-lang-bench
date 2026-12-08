"""Deterministic ground truth and grading suite for CoT-Lang-Bench v5 Formal Audit Shard B.

Covers four stateful multi-document Chinese regulatory/industrial/compliance audit tasks
(`v5_audit_08` .. `v5_audit_11`, `density_group: "cjk_dense"`):
- v5_audit_08: Multi-center Phase-III clinical trial CRO net evaluable enrollment cap,
  dual-clock SUSAR unblinding/CDE reporting (calendar days vs statutory make-up workdays) & milestone deductions
- v5_audit_09: China National ETS cross-plant quota clearing, 5% single-entity restarted CCER cap,
  unbundled GEC exclusion & EU CBAM Annex-II precursor embedded carbon / paid carbon price deduction
- v5_audit_10: Utility-scale wind-solar-storage power spot + CfD settlement, 105% over-contracting profit
  clawback, bundled vs unbundled GEC inventory & Northwest "Two Rules" / 8%-capped ancillary cost allocation
- v5_audit_11: Multinational semiconductor equipment 4-tier BOM ECCN De Minimis look-through,
  Second Incorporation Principle quarterly FX shield transitions & dual-cap export license ledger

Scoring contract (10.0 points total):
- Pass 1 (6.0 points): Defect localization on `confirmed_defect_ids` using exact recall
  minus false-positive penalty: max(0.0, 6.0 * (TP - FP) / |TRUE_DEFECTS|).
  Any FP > 0 or FN > 0 forces `passed = False`.
- Pass 2 (4.0 points): Exact verification across 6 `recalculated_metrics` fields
  (strict boolean identity for bool fields, exact Decimal equality for integer counts/tons/MWh,
  and <= 0.01 cent-level tolerance for currency fields).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


AUDIT_SPECS: dict[str, dict[str, Any]] = {
    "v5_audit_08": {
        "true_defects": {
            "D4-E04",
            "D4-E09",
            "D4-E10",
            "D4-E14",
            "D5-S02",
            "D5-S03",
        },
        "defects": {
            "D4-E04",
            "D4-E09",
            "D4-E10",
            "D4-E14",
            "D5-S02",
            "D5-S03",
        },
        "decoys": {
            "D4-E03",
            "D4-E07",
            "D4-E08",
            "D4-E11",
            "D5-S01",
        },
        "metrics": {
            "year_end_net_evaluable_subjects": {
                "kind": "exact_decimal",
                "expected": Decimal("249"),
            },
            "total_over_cap_truncated_subjects": {
                "kind": "exact_decimal",
                "expected": Decimal("3"),
            },
            "pv_and_susar_violation_case_count": {
                "kind": "exact_decimal",
                "expected": Decimal("2"),
            },
            "total_milestone_late_penalty_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("236000"),
            },
            "total_enforceable_deduction_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("780000"),
            },
            "net_2026_payable_to_cro_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("30685000"),
            },
        },
    },
    "v5_audit_09": {
        "true_defects": {
            "D4-E06",
            "D4-E08",
            "D4-E11",
            "D4-E14",
            "D5-S02",
            "D5-S03",
        },
        "defects": {
            "D4-E06",
            "D4-E08",
            "D4-E11",
            "D4-E14",
            "D5-S02",
            "D5-S03",
        },
        "decoys": {
            "D4-E03",
            "D4-E04",
            "D4-E05",
            "D4-E12",
            "D5-S01",
        },
        "metrics": {
            "group_total_verified_ets_emissions_tco2e": {
                "kind": "exact_decimal",
                "expected": Decimal("2592000"),
            },
            "group_total_ets_clearing_shortfall_tco2e": {
                "kind": "exact_decimal",
                "expected": Decimal("84000"),
            },
            "ets_shortfall_admin_penalty_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("42000000"),
            },
            "eu_export_total_cbam_embedded_tco2e": {
                "kind": "exact_decimal",
                "expected": Decimal("69300"),
            },
            "cbam_deductible_domestic_carbon_cost_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("160000"),
            },
            "net_cbam_certificate_payable_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("33348800"),
            },
        },
    },
    "v5_audit_10": {
        "true_defects": {
            "D4-E06",
            "D4-E10",
            "D4-E13",
            "D5-S01",
            "D5-S02",
            "D5-S03",
        },
        "defects": {
            "D4-E06",
            "D4-E10",
            "D4-E13",
            "D5-S01",
            "D5-S02",
            "D5-S03",
        },
        "decoys": {
            "D4-E04",
            "D4-E08",
            "D4-E09",
            "D4-E14",
            "D5-S04",
        },
        "metrics": {
            "monthly_over_contract_clawback_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("288700"),
            },
            "monthly_net_energy_revenue_base_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("11957300"),
            },
            "free_tradable_unbundled_gec_count": {
                "kind": "exact_decimal",
                "expected": Decimal("13000"),
            },
            "two_rules_total_assessment_penalty_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("114000"),
            },
            "capped_ancillary_peaking_share_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("956584"),
            },
            "final_sept_net_settlement_receivable_yuan": {
                "kind": "currency_cent",
                "expected": Decimal("11214216"),
            },
        },
    },
    "v5_audit_11": {
        "true_defects": {
            "D4-E05",
            "D4-E08",
            "D4-E12",
            "D4-E14",
            "D5-S01",
            "D5-S03",
        },
        "defects": {
            "D4-E05",
            "D4-E08",
            "D4-E12",
            "D4-E14",
            "D5-S01",
            "D5-S03",
        },
        "decoys": {
            "D4-E04",
            "D4-E06",
            "D4-E10",
            "D4-E13",
            "D5-S02",
        },
        "metrics": {
            "sep30_tier_g_controlled_us_content_usd": {
                "kind": "currency_cent",
                "expected": Decimal("85500"),
            },
            "dec31_tier_g_controlled_us_content_usd": {
                "kind": "currency_cent",
                "expected": Decimal("74100"),
            },
            "dec31_tier_r_controlled_us_content_usd": {
                "kind": "currency_cent",
                "expected": Decimal("90000"),
            },
            "requires_tier_g_license_at_catalog_dec31": {
                "kind": "bool",
                "expected": False,
            },
            "total_uncovered_violating_export_usd": {
                "kind": "currency_cent",
                "expected": Decimal("1992000"),
            },
            "required_vsd_compliance_provision_usd": {
                "kind": "currency_cent",
                "expected": Decimal("498000"),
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
        if s.startswith("$"):
            s = s[1:].strip()
        for suffix in (
            "元",
            "美元",
            "USD",
            "股",
            "人",
            "例",
            "次",
            "分钟",
            "吨",
            "tCO2e",
            "张",
            "MWh",
            "兆瓦时",
            "台",
        ):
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
        raise KeyError(f"Unknown formal audit Shard B task_id: {task_id!r}")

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
