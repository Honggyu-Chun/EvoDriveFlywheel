"""Score Level B alerts only against versioned, independently reviewed intervals."""

from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
from pathlib import Path

from phase6_diagnostic_inputs import CPU_SOURCE, OBSERVATIONS, OUTCOME
from phase6_export import project_source, read_json
from phase6_export_validation import RECORD_LIMIT, digest, integer, require


POLICY = "phase6-trigger-matching-policy/v1"
REFERENCE = "phase6-trigger-human-reference/v2"
WINDOW_STATES = {"COMPLETE", "UNINSPECTED", "UNRESOLVED"}


def ratio(numerator, denominator, reason=None):
    if reason is None and denominator == 0:
        reason = "zero_denominator"
    return {
        "state": "COMPUTED" if reason is None else "UNCOMPUTED",
        "numerator": numerator,
        "denominator": denominator,
        "value": numerator / denominator if reason is None else None,
        "reason": reason,
    }


def timestamp(value):
    require(isinstance(value, str), "timestamp with explicit UTC offset required")
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(when.utcoffset() is not None, "timestamp with explicit UTC offset required")
    return when


def sealed_timestamp(attempt, name, field):
    entry = attempt.manifest["files"].get(name)
    require(entry is not None, f"Human Reference requires sealed {name}")
    value, data = read_json(attempt.path / name)
    require(
        len(data) == entry["bytes"]
        and hashlib.sha256(data).hexdigest() == entry["sha256"],
        f"sealed Human Reference clock source changed: {name}",
    )
    try:
        return timestamp(value.get(field))
    except ValueError as error:
        raise ValueError(f"invalid sealed {name}.{field}: {error}") from error


def read_link(project, attempts, spec):
    path, expected = spec
    path = project_source(project, Path(path))
    require(
        all(not path.is_relative_to(attempt.path) for attempt in attempts),
        "review or policy must be separate from every source seal",
    )
    value, data = read_json(path)
    sha = hashlib.sha256(data).hexdigest()
    require(
        sha == digest(expected), "matching policy or Human Reference SHA-256 mismatch"
    )
    require(
        value.get("evaluation_batch_id") == attempts[0].identity["evaluation_batch_id"]
        and value.get("data_role") == "evaluation_only",
        "review or policy targets a different batch or data role",
    )
    return value, sha


def load_review(project, attempts, policy_spec, review_spec):
    if policy_spec is None or review_spec is None:
        return (
            {
                "state": "NOT_SUPPLIED"
                if policy_spec is None
                else "WAITING_FOR_REFERENCE"
            },
            {"state": "NOT_SUPPLIED" if review_spec is None else "WAITING_FOR_POLICY"},
        )
    policy, policy_sha = read_link(project, attempts, policy_spec)
    review, review_sha = read_link(project, attempts, review_spec)
    cpu = attempts[0].source_kind == CPU_SOURCE
    require(
        review.get("schema") == REFERENCE,
        f"confirmatory scoring requires {REFERENCE}",
    )
    require(
        policy.get("schema") == POLICY
        and policy.get("source_kind")
        == (CPU_SOURCE if cpu else "preregistered_matching_policy")
        and review.get("source_kind")
        == (CPU_SOURCE if cpu else "independent_human_review")
        and review.get("policy_sha256") == policy_sha
        and review.get("independent_annotation") is True
        and isinstance(review.get("review_revision"), str)
        and bool(review["review_revision"]),
        "independent Human Reference and its exact registered policy are required",
    )
    require(
        isinstance(policy.get("policy_id"), str)
        and bool(policy["policy_id"])
        and policy.get("warning_kind") == "longitudinal_ttc"
        and policy.get("time_clock") == "route_time_us"
        and policy.get("matching") == "same_actor_unique_reference_then_first_detection"
        and integer(policy.get("before_us"))
        and integer(policy.get("after_us")),
        "matching policy must explicitly specify same-actor temporal bounds and matching method",
    )
    registered = timestamp(policy.get("registered_at"))
    reviewed = timestamp(review.get("reviewed_at"))
    require(
        registered < reviewed, "matching policy must predate the independent review"
    )
    require(
        isinstance(review.get("attempts"), list), "invalid Human Reference inventory"
    )
    attempts_by_key = {
        (attempt.identity["evaluation_run_id"], attempt.identity["attempt_id"]): attempt
        for attempt in attempts
    }
    native_starts = {}
    if not cpu:
        for key, attempt in attempts_by_key.items():
            if attempt.outcome["state"] in ("completed", "driving_failed"):
                started = sealed_timestamp(attempt, "attempt.json", "started_at")
                require(
                    registered < started,
                    "matching policy must be registered before native Attempt start",
                )
                native_starts[key] = started
    records = {}
    for row in review["attempts"]:
        require(isinstance(row, dict), "invalid Human Reference Attempt record")
        key = (row.get("evaluation_run_id"), row.get("attempt_id"))
        require(
            all(isinstance(item, str) for item in key),
            "invalid Human Reference Attempt identity",
        )
        attempt = attempts_by_key.get(key)
        require(
            attempt is not None
            and key not in records
            and attempt.outcome["state"] in ("completed", "driving_failed")
            and row.get("input_manifest_sha256") == attempt.sha256
            and row.get("route_id") == attempt.identity["route_id"],
            "Human Reference Attempt or input seal mismatch",
        )
        started = native_starts.get(key)
        if started is None:
            started = sealed_timestamp(attempt, "attempt.json", "started_at")
            require(
                registered < started,
                "matching policy must be registered before the reviewed Attempt start",
            )
        recorded = sealed_timestamp(attempt, OUTCOME, "recorded_at")
        require(started < recorded, "sealed Attempt start must precede its outcome")
        require(
            recorded < reviewed,
            "Human Reference must postdate the sealed Attempt outcome",
        )

        obs = (record["route_time_us"] for record in attempt.journal(OBSERVATIONS))
        first = next(obs, None)
        last = first
        for last in obs:
            pass
        validate_review_rows(row, first, last, policy["warning_kind"])
        attempt.recheck_sources(("attempt.json", OUTCOME, OBSERVATIONS))
        records[key] = row
    return (
        {
            "state": "VERIFIED",
            "sha256": policy_sha,
            "policy_id": policy["policy_id"],
            "registered_at": policy["registered_at"],
            "warning_kind": policy["warning_kind"],
            "matching": policy["matching"],
            "before_us": policy["before_us"],
            "after_us": policy["after_us"],
            "time_clock": policy["time_clock"],
        },
        {
            "state": "VERIFIED",
            "schema": review["schema"],
            "sha256": review_sha,
            "review_revision": review["review_revision"],
            "reviewed_at": review["reviewed_at"],
            "records": records,
        },
    )


def validate_review_rows(row, first, last, warning_kind):
    windows, positives, duration = (
        row.get("review_windows"),
        row.get("positive_events"),
        row.get("review_duration_us"),
    )
    require(
        isinstance(windows, list)
        and isinstance(positives, list)
        and (duration is None or integer(duration)),
        "Human Reference windows, positives or duration are invalid",
    )
    prior_end = first
    for window in windows:
        require(
            isinstance(window, dict)
            and window.get("state") in WINDOW_STATES
            and integer(window.get("start_us"))
            and integer(window.get("end_us_exclusive"))
            and first is not None
            and prior_end
            <= window["start_us"]
            < window["end_us_exclusive"]
            <= last + 1,
            "Human Reference review windows overlap or leave the sealed observation span",
        )
        prior_end = window["end_us_exclusive"]
    ids = set()
    for event in positives:
        require(
            isinstance(event, dict) and event.get("event_type") == warning_kind,
            f"Human Reference positive event_type must match policy warning_kind {warning_kind}",
        )
        require(
            isinstance(event.get("human_event_id"), str)
            and event["human_event_id"]
            and event["human_event_id"] not in ids
            and integer(event.get("actor_id"))
            and integer(event.get("start_us"))
            and integer(event.get("end_us_exclusive"))
            and first is not None
            and first <= event["start_us"] < event["end_us_exclusive"] <= last + 1,
            "Human Reference positive is duplicated or outside the sealed observation span",
        )
        ids.add(event["human_event_id"])


def match_attempt(alerts, row, policy):
    windows = row["review_windows"]
    starts = [window["start_us"] for window in windows]

    def window_state(start, end):
        index = bisect_left(starts, start + 1) - 1
        if index >= 0 and end <= windows[index]["end_us_exclusive"]:
            return windows[index]["state"]
        return "UNINSPECTED"

    alert_clocks = {
        item["event_id"]: item["detected"]["route_time_us"] for item in alerts
    }
    by_actor = defaultdict(list)
    for item in alerts:
        by_actor[item["actor_id"]].append(
            (alert_clocks[item["event_id"]], item["event_id"])
        )
    for timeline in by_actor.values():
        timeline.sort()

    references = {}
    neighbors = defaultdict(list)
    edges = 0
    for event in row["positive_events"]:
        human_id = event["human_event_id"]
        first = max(0, event["start_us"] - policy["before_us"])
        last = event["end_us_exclusive"] + policy["after_us"]
        references[human_id] = window_state(first, last)
        timeline = by_actor[event["actor_id"]]
        low = bisect_left(timeline, (first, ""))
        high = bisect_left(timeline, (last, ""))
        edges += high - low
        require(
            edges <= RECORD_LIMIT,
            "Human Reference temporal match graph exceeds reporting budget",
        )
        for _, alert in timeline[low:high]:
            neighbors[alert].append(human_id)
    ambiguous = {key for ids in neighbors.values() if len(ids) > 1 for key in ids}
    eligible = defaultdict(list)
    alerts_out = {}
    for alert, stamp in alert_clocks.items():
        links = neighbors[alert]
        status = window_state(stamp, stamp + 1)
        if status == "COMPLETE":
            if not links:
                status = "FALSE_POSITIVE"
            elif (
                len(links) > 1
                or links[0] in ambiguous
                or references[links[0]] != "COMPLETE"
            ):
                status = "UNRESOLVED"
            else:
                eligible[links[0]].append(alert)
                continue
        alerts_out[alert] = {"state": status, "compatible_human_ids": links}
    refs_out = {}
    for human_id, state in references.items():
        if state == "COMPLETE":
            if human_id in ambiguous:
                state = "UNRESOLVED"
            elif candidates := eligible[human_id]:
                ordered = sorted(candidates, key=lambda key: (alert_clocks[key], key))
                for index, alert in enumerate(ordered):
                    alerts_out[alert] = {
                        "state": "TRUE_POSITIVE"
                        if index == 0
                        else "DUPLICATE_FALSE_POSITIVE",
                        "compatible_human_ids": [human_id],
                    }
                state = "DETECTED"
            else:
                state = "FALSE_NEGATIVE"
        refs_out[human_id] = state
    return alerts_out, refs_out


def score_warning_reviews(results, policy, review):
    verified = policy["state"] == review["state"] == "VERIFIED"
    if not verified:
        missing = []
        if policy["state"] == "NOT_SUPPLIED":
            missing.append("preregistered_matching_policy_not_supplied")
        if review["state"] == "NOT_SUPPLIED":
            missing.append("independent_human_reference_not_supplied")
        reason = ";".join(missing)
        return {
            "policy": policy,
            "human_reference": review,
            "scope": "UNCOMPUTED",
            "precision": ratio(None, None, reason),
            "recall": ratio(None, None, reason),
            "duplicate_alert_fraction": ratio(None, None, reason),
            "review_duration_us": {
                "value": None,
                "reason": "independent_review_duration_unavailable",
            },
            "counts": None,
            "attempts": [],
        }
    totals, output, durations = Counter(), [], []
    for result in results:
        if result["disposition"] != "OFFICIAL_RESULT":
            continue
        key = (result["evaluation_run_id"], result["attempt_id"])
        row = review["records"].get(key)
        detections = [
            item
            for item in result["warning_episodes"]
            if item["state"] == "DETECTED"
            and item.get("warning_kind") == policy["warning_kind"]
        ]
        if row is None or result["trigger_scope"] != "INSPECTED":
            alerts = {
                item["event_id"]: {"state": "UNINSPECTED", "compatible_human_ids": None}
                for item in detections
            }
            references = (
                {
                    item["human_event_id"]: "UNINSPECTED"
                    for item in row["positive_events"]
                }
                if row
                else {}
            )
        else:
            alerts, references = match_attempt(detections, row, policy)
        a = Counter(item["state"] for item in alerts.values())
        r = Counter(references.values())
        totals.update(
            {
                "true_positive": a["TRUE_POSITIVE"],
                "false_positive": a["FALSE_POSITIVE"] + a["DUPLICATE_FALSE_POSITIVE"],
                "duplicate_false_positive": a["DUPLICATE_FALSE_POSITIVE"],
                "false_negative": r["FALSE_NEGATIVE"],
                "uninspected_alerts": a["UNINSPECTED"],
                "unresolved_alerts": a["UNRESOLVED"],
                "uninspected_human_events": r["UNINSPECTED"],
                "unresolved_human_events": r["UNRESOLVED"],
                "attempts_without_complete_review_or_detector_journal": int(
                    row is None
                    or result["trigger_scope"] != "INSPECTED"
                    or not any(
                        window["state"] == "COMPLETE"
                        for window in row["review_windows"]
                    )
                ),
            }
        )
        durations.append(row.get("review_duration_us") if row else None)
        output.append(
            {
                "evaluation_run_id": key[0],
                "attempt_id": key[1],
                "input_manifest_sha256": result["input_manifest_sha256"],
                "review_windows": row["review_windows"] if row else None,
                "alerts": alerts,
                "human_events": references,
            }
        )
    tp = totals["true_positive"]
    return {
        "policy": policy,
        "human_reference": {
            key: value for key, value in review.items() if key != "records"
        },
        "scope": "independently_reviewed_resolved_subset",
        "precision": ratio(tp, tp + totals["false_positive"]),
        "recall": ratio(tp, tp + totals["false_negative"]),
        "duplicate_alert_fraction": ratio(
            totals["duplicate_false_positive"], tp + totals["false_positive"]
        ),
        "review_duration_us": (
            {"value": sum(durations), "reason": None}
            if durations and all(integer(item) for item in durations)
            else {"value": None, "reason": "independent_review_duration_incomplete"}
        ),
        "counts": dict(totals),
        "attempts": output,
    }
