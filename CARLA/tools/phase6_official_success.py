"""Bench2Drive 0.0.4 Route verdict and the Phase 6 frozen Dev10 gate."""

import hashlib
from pathlib import Path

from phase6_diagnostic_inputs import NATIVE_SOURCE
from phase6_eval import COMPLETED, DRIVING_FAILURES, MANIFEST
from phase6_export import INFRACTIONS, project_source, read_json
from phase6_export_validation import digest, integer
from phase6_trigger_review import ratio, timestamp


REGISTRATION_SCHEMA = "phase6-official-dev10-registration/v1"
PURPOSE = "official_dev10_initial_evaluation"
FROZEN_CATALOG_SHA256 = (
    "1c9e64ff33fbb76f4aa0fd958f0eee3a07ae6fa350750e20b2e40ac4dba59632"
)
FROZEN_ROUTE_COUNT = 10
EXCLUDED_INFRACTION = "min_speed_infractions"
REQUIRED_INFRACTIONS = frozenset(INFRACTIONS.values()) | {
    EXCLUDED_INFRACTION,
    "route_timeout",
}


def route_success(record):
    """Apply the public success rule to a complete RouteRecord infraction inventory."""
    result = {
        "state": "UNVERIFIED",
        "value": None,
        "reason": "official_checkpoint_unavailable",
        "blocking_infraction_counts": None,
    }
    if not isinstance(record, dict):
        return result
    status = record.get("status")
    if not isinstance(status, str) or status not in COMPLETED | DRIVING_FAILURES:
        return {**result, "reason": "official_status_unverified"}
    infractions = record.get("infractions")
    if (
        not isinstance(infractions, dict)
        or not REQUIRED_INFRACTIONS <= infractions.keys()
    ):
        return {**result, "reason": "official_infraction_inventory_incomplete"}
    if any(
        not isinstance(items, list) or any(not isinstance(item, str) for item in items)
        for items in infractions.values()
    ):
        return {**result, "reason": "official_infraction_inventory_malformed"}
    if "num_infractions" in record:
        count = record["num_infractions"]
        if not integer(count) or count != sum(
            len(items) for items in infractions.values()
        ):
            return {
                **result,
                "reason": "official_infraction_total_disagrees_with_lists",
            }
    blocking = {
        name: len(items)
        for name, items in sorted(infractions.items())
        if name != EXCLUDED_INFRACTION and items
    }
    success = status in COMPLETED and not blocking
    return {
        "state": "SUCCESS" if success else "FAILURE",
        "value": success,
        "reason": None
        if success
        else "official_route_not_completed"
        if status not in COMPLETED
        else "official_non_min_speed_infractions",
        "blocking_infraction_counts": blocking,
    }


def checked_time(value):
    try:
        return timestamp(value)
    except (ValueError, OverflowError):
        return None


def frozen_catalog():
    catalog, raw = read_json(MANIFEST)
    sha = hashlib.sha256(raw).hexdigest()
    if sha != FROZEN_CATALOG_SHA256:
        return None
    return catalog


def registration_status(project, spec, *, inputs, plan, run_sha, catalog):
    base = {"state": "UNVERIFIED", "sha256": None, "decision_id": None}
    if spec is None:
        return {
            **base,
            "state": "NOT_SUPPLIED",
            "reason": "official_dev10_purpose_registration_not_supplied",
        }
    try:
        path = project_source(project, Path(spec[0]))
        if any(path.is_relative_to(item.path) for item in inputs):
            return {**base, "reason": "registration_must_be_outside_input_seals"}
        expected = digest(spec[1])
        data, raw = read_json(path)
    except (ValueError, OSError):
        return {**base, "reason": "official_dev10_registration_unreadable"}
    sha = hashlib.sha256(raw).hexdigest()
    if sha != expected:
        return {**base, "reason": "official_dev10_registration_sha256_mismatch"}
    base["sha256"] = sha
    if (
        data.get("schema") != REGISTRATION_SCHEMA
        or data.get("data_role") != "evaluation_only"
        or data.get("source_kind") != "approved_official_dev10_registration"
        or data.get("evaluation_purpose") != PURPOSE
        or not isinstance(data.get("decision_id"), str)
        or not data["decision_id"].strip()
    ):
        return {**base, "reason": "official_dev10_evaluation_purpose_unverified"}
    if (
        catalog is None
        or data.get("evaluation_batch_id") != plan["run_id"]
        or data.get("input_run_sha256") != run_sha
        or data.get("route_catalog_sha256") != FROZEN_CATALOG_SHA256
        or data.get("official_dev10_xml_sha256")
        != catalog["benchmark_source"]["sha256"]
        or data.get("route_ids")
        != [route["route"] for route in catalog["sets"]["dev10"]]
    ):
        return {**base, "reason": "registration_does_not_bind_frozen_dev10_run"}
    approved, started = (
        checked_time(data.get("approved_at")),
        checked_time(plan.get("started_at")),
    )
    if approved is None or started is None or approved >= started:
        return {
            **base,
            "reason": "official_dev10_approval_not_verified_before_run_start",
        }
    return {
        "state": "VERIFIED",
        "sha256": sha,
        "decision_id": data["decision_id"],
        "approved_at": data["approved_at"],
        "evaluation_purpose": PURPOSE,
        "reason": None,
    }


def first_route_evidence(routes, results, run_started_at):
    """Select the Runner's first physical ordinal per frozen Route."""
    started = checked_time(run_started_at)
    evidence, excluded, starts = [], [], []
    for route in routes:
        observed = [item for item in results if item["route_id"] == route]
        initial = [
            item for item in observed if item["attempt_id"].startswith("000001-")
        ]
        excluded.extend(
            {
                "route_id": route,
                "evaluation_run_id": item["evaluation_run_id"],
                "attempt_id": item["attempt_id"],
                "input_manifest_sha256": item["input_manifest_sha256"],
                "reason": "later_physical_attempt"
                if item["attempt_id"][:6] != "000000"
                else "invalid_physical_attempt_ordinal",
            }
            for item in observed
            if not item["attempt_id"].startswith("000001-")
        )
        row = {
            "route_id": route,
            "first_attempt_ids": [item["attempt_id"] for item in initial],
        }
        if len(initial) != 1:
            reason = (
                "missing_first_physical_attempt"
                if not initial
                else "multiple_first_physical_attempts"
            )
            evidence.append({**row, "state": "UNVERIFIED", "reason": reason})
            continue
        item = initial[0]
        row.update(
            {
                key: item[key]
                for key in (
                    "evaluation_run_id",
                    "attempt_id",
                    "input_manifest_sha256",
                    "attempt_state",
                )
            }
        )
        verdict = item["bench2drive_route_success"]
        began = checked_time(item["attempt_started_at"])
        row["attempt_started_at"] = item["attempt_started_at"]
        if item["disposition"] != "OFFICIAL_RESULT":
            reason = "first_attempt_has_no_official_evaluator_result"
        elif item["official_route_result_eligible"] is not True:
            reason = "first_attempt_not_official_result_eligible"
        elif verdict["state"] not in ("SUCCESS", "FAILURE"):
            reason = verdict["reason"]
        elif began is None or started is None or began < started:
            reason = "first_attempt_start_clock_unverified"
        elif any(item["attempt_id"].startswith("000000-") for item in observed):
            reason = "invalid_physical_attempt_ordinal"
        elif any(
            later is not item
            and (later_start := checked_time(later["attempt_started_at"])) is not None
            and later_start <= began
            for later in observed
        ):
            reason = "later_attempt_clock_conflicts_with_original_attempt"
        else:
            reason = None
        if reason is None:
            starts.append(began)
        evidence.append(
            {
                **row,
                "state": verdict["state"] if reason is None else "UNVERIFIED",
                "reason": verdict["reason"] if reason is None else reason,
            }
        )
    order_verified = len(starts) == len(routes) and all(
        a < b for a, b in zip(starts, starts[1:])
    )
    return evidence, excluded, order_verified


def dev10_success(plan, results, *, source_kind, catalog, registration):
    reasons = []
    if source_kind != NATIVE_SOURCE:
        reasons.append("source_not_native_carla_evaluation")
    routes = [item["route"] for item in catalog["sets"]["dev10"]] if catalog else []
    if len(routes) != FROZEN_ROUTE_COUNT or len(set(routes)) != FROZEN_ROUTE_COUNT:
        reasons.append("frozen_dev10_catalog_unverified")
    elif (
        plan["set"] != "dev10"
        or plan["route_ids"] != routes
        or plan["routes"] != catalog["sets"]["dev10"]
    ):
        reasons.append("run_is_not_full_frozen_dev10")
    if registration["state"] != "VERIFIED":
        reasons.append(registration["reason"])
    evidence, excluded, order_verified = [], [], False
    if len(routes) == FROZEN_ROUTE_COUNT and plan["set"] == "dev10":
        evidence, excluded, order_verified = first_route_evidence(
            routes, results, plan.get("started_at")
        )
        if any(row["state"] == "UNVERIFIED" for row in evidence):
            reasons.append("one_or_more_original_dev10_attempts_unverified")
        elif not order_verified:
            reasons.append("original_dev10_attempt_order_unverified")
    metric = (
        ratio(None, None, reasons[0])
        if reasons
        else ratio(
            sum(row["state"] == "SUCCESS" for row in evidence), FROZEN_ROUTE_COUNT
        )
    )
    return (
        {**metric, "denominator_unit": "unique_frozen_dev10_first_evaluation_routes"},
        {
            "expected_route_count": FROZEN_ROUTE_COUNT,
            "expected_routes": routes,
            "frozen_catalog_sha256": FROZEN_CATALOG_SHA256,
            "official_dev10_xml_sha256": catalog["benchmark_source"]["sha256"]
            if catalog
            else None,
            "registration": registration,
            "blockers": reasons,
            "first_attempt_order_verified": order_verified,
            "first_attempt_evidence": evidence,
            "excluded_later_or_invalid_attempts": excluded,
        },
    )
