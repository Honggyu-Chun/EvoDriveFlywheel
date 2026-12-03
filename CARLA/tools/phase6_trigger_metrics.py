"""Evaluate Phase 6 triggers and retained evidence from one sealed evaluation batch."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile

from phase6_diagnostic_inputs import (
    CPU_SOURCE,
    EVENTS,
    NATIVE_SOURCE,
    OBSERVATIONS,
    OUTCOME,
    SealedAttempt,
    known_clock,
    source_clock,
)
from phase6_export import (
    INFRACTIONS,
    MANIFEST_LIMIT,
    OFFICIAL,
    project_source,
    read_json,
    sync_directory,
)
from phase6_export_media import (
    CLIPS,
    OFFICIAL_TRIGGERS,
    RAW_CLIPS,
    SIGNALS,
    STATUS,
    WarningLifecycle,
)
from phase6_export_tiers import CLIPS as SIX_CLIPS
from phase6_export_validation import integer, message_sha, require
from phase6_official_success import (
    dev10_success,
    frozen_catalog,
    registration_status,
    route_success,
)
from phase6_trigger_review import load_review, ratio, score_warning_reviews
from probe.phase6_records import ROUTE_TIMEOUT_TYPE


SCHEMA = "phase6-trigger-validation/v2"
TERMINAL = {"completed", "driving_failed"}
HARD_TYPES = {
    key: value for key, value in INFRACTIONS.items() if key in OFFICIAL_TRIGGERS
}
MEDIA_INDEX = {
    "front_source_jpeg": RAW_CLIPS,
    "front_encoded_video": CLIPS,
    "six_camera_detail_pack": SIX_CLIPS,
}
CLOCK_KEYS = ("world_frame", "simulation_time_us", "route_time_us")


def delay(later, earlier):
    if not (known_clock(later) and known_clock(earlier)):
        return {"delta": None, "reason": "origin_or_detection_clock_unavailable"}
    delta = {key: later[key] - earlier[key] for key in CLOCK_KEYS}
    return (
        {"delta": delta, "reason": None}
        if min(delta.values()) >= 0
        else {"delta": None, "reason": "clock_order_unverified"}
    )


def signal_scope(attempt):
    if attempt.manifest["profile"]["mode"] != "full":
        return "NOT_REQUESTED", "full_trigger_capture_not_requested"
    if (
        attempt.manifest["telemetry"]["state"] != "complete"
        or STATUS not in attempt.manifest["files"]
    ):
        return "UNINSPECTED", "sealed_telemetry_or_trigger_status_incomplete"
    status, _ = read_json(attempt.path / STATUS)
    issues = status.get("issues")
    if (
        status.get("state") not in ("complete", "partial")
        or status.get("evaluator_completed") is not True
        or not isinstance(status.get("last_observed_clock"), dict)
        or not known_clock(source_clock(status["last_observed_clock"]))
        or not isinstance(issues, dict)
        or set(issues) - {"reference_partial"}
    ):
        return "UNINSPECTED", "trigger_journal_finalization_or_integrity_unconfirmed"
    return "INSPECTED", None


def native_events(attempt):
    grouped = {}
    for row in attempt.journal(EVENTS):
        event = row["event_id"]
        if event not in grouped:
            grouped[event] = {
                "first": row,
                "latest": row,
                "revision_count": 0,
                "clocks": set(),
                "conflict": False,
            }
        record = grouped[event]
        keys = (
            "original_event_key",
            "event_type",
            "criterion",
            "actor_id",
            "criterion_subject_id",
            "native_event_id",
        )
        record["conflict"] |= any(
            record["first"].get(key) != row.get(key) for key in keys
        )
        native_id = row.get("native_event_id")
        record["conflict"] |= (
            native_id is not None
            and not (integer(native_id) or isinstance(native_id, str))
        ) or any(
            row.get(key) is not None and not integer(row[key])
            for key in ("actor_id", "criterion_subject_id")
        )
        occurred = source_clock(row, "occurred_")
        if known_clock(occurred):
            record["clocks"].add(tuple(occurred.values()))
        record["latest"] = row
        record["revision_count"] += 1
    keys = Counter(record["first"]["original_event_key"] for record in grouped.values())
    native_ids = Counter(
        (row["criterion"], row["native_event_id"])
        for record in grouped.values()
        if (row := record["first"]).get("native_event_id") is not None
        and not record["conflict"]
    )
    for record in grouped.values():
        first = record["first"]
        native = first.get("native_event_id")
        record["alias"] = keys[first["original_event_key"]] > 1 or (
            native is not None
            and not record["conflict"]
            and native_ids[first["criterion"], native] > 1
        )
        record["conflict"] |= len(record["clocks"]) > 1
    return grouped


def official_inventory(attempt, detections, inspected):
    original = (
        attempt.outcome["official_record"]["infractions"]
        if (isinstance(attempt.outcome["official_record"].get("infractions"), dict))
        else None
    )
    records = native_events(attempt)
    observations = defaultdict(list)
    for event, record in records.items():
        current = record["latest"]
        kind = current["event_type"]
        if kind in HARD_TYPES:
            payload = current.get("payload")
            message = payload.get("message") if isinstance(payload, dict) else None
            observations[kind, message_sha(message)].append(event)
    versions = sum(record["revision_count"] - 1 for record in records.values())
    aliases = sum(record["alias"] for record in records.values())
    if original is None:
        return {
            "reference_state": "UNINSPECTED",
            "reference_reason": "official_infraction_inventory_unavailable",
            "counts": {},
            "groups": [],
            "events": [],
            "unmapped_official_counts": {},
            "duplicate_source_alias_rows": aliases,
            "additional_native_event_revisions": versions,
        }
    groups = defaultdict(list)
    for kind, label in HARD_TYPES.items():
        messages = original.get(label, [])
        require(
            isinstance(messages, list)
            and all(isinstance(item, str) for item in messages),
            f"unreadable official infraction inventory: {label}",
        )
        for index, message in enumerate(messages):
            groups[kind, message_sha(message)].append(index)
    counts, exceptions, events = Counter(), [], []
    for (kind, sha), indices in groups.items():
        counts["official_events"] += len(indices)
        found = observations.pop((kind, sha), [])
        if len(found) > len(indices) or any(
            records[event]["conflict"] or records[event]["alias"] for event in found
        ):
            counts["unresolved"] += len(indices)
            exceptions.append(
                {
                    "type": kind,
                    "official_message_sha256": sha,
                    "official_indices": indices,
                    "native_event_ids": found,
                    "state": "UNRESOLVED",
                    "reason": "ambiguous_or_conflicting_native_source",
                }
            )
            continue
        for event in found:
            record = records[event]
            first, current = record["first"], record["latest"]
            seen, occurred = (
                source_clock(first, "first_seen_"),
                source_clock(current, "occurred_"),
            )
            signal = detections.get(event)
            if signal:
                # The seal verifier already binds this signal to the first native row.
                require(
                    signal["level"] == "A"
                    and signal["actor_id"] == first["actor_id"]
                    and signal["event_type"] == kind
                    and signal["source"]["original_event_key"]
                    == first["original_event_key"]
                    and source_clock(signal["source"]) == seen,
                    "official detector parity differs from the sealed Event",
                )
                detected = source_clock(signal["source"])
                state = "DETECTED"
            else:
                detected = dict.fromkeys(CLOCK_KEYS)
                state = "MISSING_DETECTION" if inspected else "UNINSPECTED"
            counts[state.lower()] += 1
            events.append(
                {
                    "event_type": kind,
                    "official_message_sha256": sha,
                    "official_entry_index": indices[0] if len(indices) == 1 else None,
                    "official_entry_group_size": len(indices),
                    "event_id": event,
                    "original_event_key": first["original_event_key"],
                    "native_event_id": first.get("native_event_id"),
                    "actor_id": first["actor_id"],
                    "criterion_subject_id": current.get("criterion_subject_id"),
                    "revision_count": record["revision_count"],
                    "state": state,
                    "occurred": occurred,
                    "first_seen": seen,
                    "detected": detected,
                    "occurrence_to_detection": delay(detected, occurred),
                    "first_seen_to_detection": delay(detected, seen),
                    **(
                        {
                            "occurrence_missing_reason": current.get(
                                "occurred_time_missing_reason"
                            )
                        }
                        if kind == ROUTE_TIMEOUT_TYPE and not known_clock(occurred)
                        else {}
                    ),
                }
            )
        if len(found) < len(indices):
            state = "MISSING_NATIVE_EVENT" if inspected else "UNINSPECTED"
            counts[state.lower()] += len(indices) - len(found)
            exceptions.append(
                {
                    "type": kind,
                    "official_message_sha256": sha,
                    "official_indices": indices,
                    "native_event_ids": found,
                    "unpaired_count": len(indices) - len(found),
                    "state": state,
                    "reason": "official_checkpoint_event_has_no_native_row",
                    **(
                        {
                            "occurred": dict.fromkeys(CLOCK_KEYS),
                            "first_seen": dict.fromkeys(CLOCK_KEYS),
                            "detected": dict.fromkeys(CLOCK_KEYS),
                            "occurrence_missing_reason": "route_timeout_node_clock_not_observed",
                        }
                        if kind == ROUTE_TIMEOUT_TYPE
                        else {}
                    ),
                }
            )
    for (kind, sha), ids in observations.items():
        counts["unmatched_native_events"] += len(ids)
        exceptions.append(
            {
                "type": kind,
                "official_message_sha256": sha,
                "native_event_ids": ids,
                "state": "UNRESOLVED",
                "reason": "native_event_absent_from_official_checkpoint",
            }
        )
    return {
        "reference_state": "AVAILABLE",
        "reference_reason": None,
        "counts": dict(counts),
        "events": events,
        "groups": exceptions,
        "unmapped_official_counts": {
            key: len(value)
            for key, value in original.items()
            if key not in HARD_TYPES.values() and isinstance(value, list) and value
        },
        "duplicate_source_alias_rows": aliases,
        "additional_native_event_revisions": versions,
    }


def warning_episodes(signals):
    lifecycle = WarningLifecycle()
    for signal in signals:
        if signal["level"] == "B":
            lifecycle.add(signal)
    episodes = []
    for event, episode in lifecycle.episodes.items():
        start = source_clock(episode.candidate["source"])
        detected = source_clock(episode.detected["source"] if episode.detected else {})
        reason = episode.ended["reason"] if episode.ended else "no_final_episode_state"
        episodes.append(
            {
                "event_id": event,
                "actor_id": episode.candidate["actor_id"],
                "warning_kind": "longitudinal_ttc",
                "state": "DETECTED" if known_clock(detected) else "CANDIDATE_ONLY",
                "onset": start,
                "detected": detected,
                "onset_to_detection": delay(detected, start),
                "resolution": "RESOLVED"
                if reason in ("recovery_confirmed", "persistence_not_met")
                else "UNRESOLVED",
                "end_reason": reason,
            }
        )
    return episodes


def frame_keys(rows, *, encoded=False):
    keys = (*CLOCK_KEYS, "pts", "pts_time_base") if encoded else CLOCK_KEYS
    return [list(row[key] for key in keys) for row in rows]


def retained_evidence(attempt, signals, inspected, official_events):
    files = attempt.manifest["files"]
    rows = {
        kind: {line["event_id"]: line for line in attempt.journal(index)}
        for kind, index in MEDIA_INDEX.items()
    }
    full = attempt.manifest["profile"]["mode"] == "full"
    six = (attempt.manifest["profile"].get("video_tiers") or {}).get(
        "six_camera_evidence"
    ) is True
    evidence = []
    official = {row["event_id"]: row["occurred"] for row in official_events}
    for event, signal in signals.items():
        trigger = signal["route_time_us"]
        detection_clock = source_clock(signal["source"])
        occurrence = official.get(event)
        for kind, journal in MEDIA_INDEX.items():
            encoded = kind == "front_encoded_video"
            requested = six if kind == "six_camera_detail_pack" else full
            row = rows[kind].get(event)
            state = (
                "NOT_REQUESTED"
                if not requested
                else "MISSING"
                if inspected
                else "UNINSPECTED"
            )
            frames, issues, window = [], [], None
            source = None
            if row is not None:
                frames = row["pts"] if encoded else row["frames"]
                require(
                    isinstance(row.get("partial_reasons"), list)
                    and row.get("state")
                    == ("partial" if row["partial_reasons"] else "complete"),
                    "sealed clip disposition or partial reasons differ",
                )
                state = row["state"].upper()
                issues = row["partial_reasons"]
                window = [
                    row["requested_start_route_time_us"],
                    row["requested_end_route_time_us_exclusive"],
                ]
                source = {
                    "file": journal,
                    "file_sha256": files[journal]["sha256"],
                    "clip_id": row["clip_id"],
                }
                if encoded and row.get("video"):
                    media = row["video"]
                    source["video"] = {
                        key: media[key]
                        for key in ("path", "sha256", "codec", "time_base")
                    }
            jpeg = rows["front_source_jpeg"].get(event)
            # Only the exact retained JPEG inventory can be a frame denominator.
            encoding = (
                ratio(len(frames), len(jpeg["frames"]))
                if encoded and row is not None and jpeg is not None
                else None
            )
            evidence.append(
                {
                    "event_id": event,
                    "level": signal["level"],
                    "actor_id": signal["actor_id"],
                    "kind": kind,
                    "state": state,
                    "source": source,
                    "requested_route_window_us": window,
                    "requested_window_reason": None
                    if window
                    else "sealed_clip_request_unavailable",
                    "retained_route_bounds_us": [
                        frames[0]["route_time_us"],
                        frames[-1]["route_time_us"],
                    ]
                    if frames
                    else None,
                    "retained_pre_frames": sum(
                        item["route_time_us"] < trigger for item in frames
                    ),
                    "retained_at_detection_frames": sum(
                        item["route_time_us"] == trigger for item in frames
                    ),
                    "retained_post_frames": sum(
                        item["route_time_us"] > trigger for item in frames
                    ),
                    "retained_frame_keys": frame_keys(frames, encoded=encoded),
                    "exact_detection_frame_retained": any(
                        source_clock(frame) == detection_clock for frame in frames
                    )
                    if state not in ("NOT_REQUESTED", "UNINSPECTED")
                    else None,
                    "exact_official_occurrence_frame_retained": any(
                        source_clock(frame) == occurrence for frame in frames
                    )
                    if occurrence
                    and known_clock(occurrence)
                    and state not in ("NOT_REQUESTED", "UNINSPECTED")
                    else None,
                    "retained_camera_samples_by_tag": dict(
                        Counter(
                            tag
                            for frame in frames
                            for tag, sample in frame["capture"]["cameras"].items()
                            if sample.get("detail", {}).get("path")
                        )
                    )
                    if kind == "six_camera_detail_pack"
                    else None,
                    "partial_reasons": issues,
                    "exact_requested_frame_retention": ratio(
                        len(frames),
                        None,
                        "producer_records_time_window_without_exact_expected_world_frame_set",
                    ),
                    "encoded_retention_of_sealed_jpeg_frames": encoding,
                }
            )
    return evidence


def inspect_attempt(attempt):
    state = attempt.outcome["state"]
    source_attempt, _ = read_json(attempt.path / "attempt.json")
    row = {
        **attempt.identity,
        "input_manifest_sha256": attempt.sha256,
        "attempt_state": state,
        "attempt_started_at": source_attempt.get("started_at"),
        "bench2drive_route_success": route_success(attempt.outcome["official_record"]),
        "official_route_result_eligible": attempt.manifest["statistics"][
            "official_route_result_eligible"
        ],
    }
    if state not in TERMINAL:
        attempt.recheck_sources(("run.json", "attempt.json", OUTCOME, OFFICIAL))
        return {
            **row,
            "disposition": "EXECUTION_ERROR",
            "reason": attempt.outcome.get("reason"),
            "official_status": None,
            "trigger_scope": "EXCLUDED",
            "trigger_scope_reason": "no_official_route_result",
        }
    attempt.check_diagnosis()
    trigger_scope, reason = signal_scope(attempt)
    inspected = trigger_scope == "INSPECTED"
    signals = list(attempt.journal(SIGNALS))
    warnings = warning_episodes(signals)
    detected = {
        line["event_id"]: line for line in signals if line["phase"] == "detected"
    }
    official = official_inventory(attempt, detected, inspected)
    evidence = retained_evidence(attempt, detected, inspected, official["events"])
    attempt.recheck_sources(
        (
            "run.json",
            "attempt.json",
            OUTCOME,
            OFFICIAL,
            EVENTS,
            OBSERVATIONS,
            SIGNALS,
            STATUS,
            *MEDIA_INDEX.values(),
        )
    )
    return {
        **row,
        "disposition": "OFFICIAL_RESULT",
        "reason": None,
        "official_status": attempt.outcome["official_record"]["status"],
        "trigger_scope": trigger_scope,
        "trigger_scope_reason": reason,
        "hard_failures": official,
        "warning_episodes": warnings,
        "retained_evidence": evidence,
        "source_files": {
            name: attempt.manifest["files"][name]
            for name in (OFFICIAL, EVENTS, SIGNALS, STATUS, *MEDIA_INDEX.values())
            if name in attempt.manifest["files"]
        },
        "duplicate_detection_rows": sum(row["phase"] == "detected" for row in signals)
        - len(detected),
    }


def latency_summary(entries):
    known = [item["delta"] for item in entries if item["delta"] is not None]
    return {
        "measured": len(known),
        "unmeasured": len(entries) - len(known),
        "simulation_us": {
            name: function(row["simulation_time_us"] for row in known)
            if known
            else None
            for name, function in (("min", min), ("median", median), ("max", max))
        },
        "route_us": {
            name: function(row["route_time_us"] for row in known) if known else None
            for name, function in (("min", min), ("median", median), ("max", max))
        },
    }


def batch_summary(results):
    terminal = [row for row in results if row["disposition"] == "OFFICIAL_RESULT"]
    completed = sum(row["attempt_state"] == "completed" for row in terminal)
    official = Counter()
    for row in terminal:
        official.update(row["hard_failures"]["counts"])
    hard_issue = (
        "no_official_route_results"
        if not terminal
        else "official_hard_failure_inventory_uninspected"
        if any(
            row["hard_failures"]["reference_state"] != "AVAILABLE" for row in terminal
        )
        else "official_events_uninspected_or_unresolved"
        if official["uninspected"] or official["unresolved"]
        else None
    )
    hard_rows = [
        event
        for row in terminal
        for event in row["hard_failures"]["events"]
        if event["state"] == "DETECTED"
    ]
    hard_with_media = 0
    for row in terminal:
        confirmed = {
            event["event_id"]
            for event in row["hard_failures"]["events"]
            if event["state"] == "DETECTED"
        }
        hard_with_media += len(
            {
                item["event_id"]
                for item in row["retained_evidence"]
                if item["event_id"] in confirmed and item["retained_frame_keys"]
            }
        )
    episodes = [item for row in terminal for item in row["warning_episodes"]]
    warnings = [item for item in episodes if item["state"] == "DETECTED"]
    evidence = [item for row in terminal for item in row["retained_evidence"]]
    coverage = {}
    for kind in MEDIA_INDEX:
        requested = [
            item
            for item in evidence
            if item["kind"] == kind and item["state"] != "NOT_REQUESTED"
        ]
        counts = Counter(item["state"] for item in requested)
        any_frame = sum(bool(item["retained_frame_keys"]) for item in requested)
        reason = "evidence_inspection_incomplete" if counts["UNINSPECTED"] else None
        coverage[kind] = {
            "requested_detected_events": len(requested),
            "states": dict(counts),
            "complete_event_coverage": ratio(
                counts["COMPLETE"], len(requested), reason
            ),
            "any_frame_event_coverage": ratio(any_frame, len(requested), reason),
        }
    return {
        "physical_attempts": len(results),
        "official_attempt_completion_rate": {
            **ratio(
                completed,
                len(terminal),
                "no_official_route_results" if not terminal else None,
            ),
            "denominator_unit": "terminal_physical_attempts_with_official_result",
        },
        "execution_errors": len(results) - len(terminal),
        "hard_failure_counts": dict(official),
        "official_hard_failure_recall": ratio(
            official["detected"],
            official["official_events"] if terminal else None,
            hard_issue,
        ),
        "official_hard_failure_any_evidence_coverage": ratio(
            hard_with_media,
            official["official_events"] if terminal else None,
            hard_issue
            or (
                "evidence_inspection_incomplete"
                if any(
                    item["level"] == "A" and item["state"] == "UNINSPECTED"
                    for item in evidence
                )
                else None
            ),
        ),
        "hard_occurrence_to_detection": latency_summary(
            [row["occurrence_to_detection"] for row in hard_rows]
        ),
        "hard_first_seen_to_detection": latency_summary(
            [row["first_seen_to_detection"] for row in hard_rows]
        ),
        "warning_onset_to_detection": latency_summary(
            [row["onset_to_detection"] for row in warnings]
        ),
        "evidence_by_requested_detected_event_and_kind": coverage,
        "review_load": {
            "retained_warning_alerts": len(warnings),
            "retained_candidate_only": len(episodes) - len(warnings),
            "unresolved_candidate_or_detection_episodes": sum(
                item["resolution"] == "UNRESOLVED" for item in episodes
            ),
            "sealed_duplicate_detection_rows": sum(
                row["duplicate_detection_rows"] for row in terminal
            ),
            "native_source_alias_rows": sum(
                row["hard_failures"]["duplicate_source_alias_rows"] for row in terminal
            ),
            "native_event_revision_rows": sum(
                row["hard_failures"]["additional_native_event_revisions"]
                for row in terminal
            ),
            "retained_clip_types_with_frames": sum(
                bool(item["retained_frame_keys"]) for item in evidence
            ),
        },
    }


def evaluate_batch(
    project,
    specs,
    *,
    allow_fixture=False,
    policy_spec=None,
    review_spec=None,
    dev10_registration_spec=None,
):
    attempts, duplicates = {}, []
    batch, run_sha = None, None
    expected_source = CPU_SOURCE if allow_fixture else NATIVE_SOURCE
    for bundle, sha in specs:
        attempt = SealedAttempt.open(
            project, Path(bundle), sha, allow_fixture=allow_fixture
        )
        identity = attempt.identity
        current_batch = identity["evaluation_batch_id"]
        current_run = attempt.manifest["files"]["run.json"]["sha256"]
        require(
            attempt.source_kind == expected_source,
            "measurement mode does not match sealed source kind",
        )
        require(
            batch is None or (batch == current_batch and run_sha == current_run),
            "input seals cross a batch or Run plan",
        )
        batch, run_sha = current_batch, current_run
        key = (identity["evaluation_run_id"], identity["attempt_id"])
        if key in attempts:
            require(
                attempts[key].sha256 == sha,
                "same Run/Attempt has conflicting input seals",
            )
            duplicates.append({**identity, "input_manifest_sha256": sha})
            continue
        attempts[key] = attempt
    require(bool(attempts), "at least one verified Attempt is required")
    first = next(iter(attempts.values()))
    plan, raw = read_json(first.path / "run.json")
    require(
        hashlib.sha256(raw).hexdigest() == run_sha, "Run plan changed after admission"
    )
    plan_routes = plan["route_ids"]
    route_order = {route: index for index, route in enumerate(plan_routes)}
    ordered = sorted(
        attempts.values(),
        key=lambda item: (
            route_order[item.identity["route_id"]],
            item.identity["attempt_id"],
        ),
    )
    results = [inspect_attempt(attempt) for attempt in ordered]
    catalog = frozen_catalog()
    registration = registration_status(
        project,
        dev10_registration_spec,
        inputs=ordered,
        plan=plan,
        run_sha=run_sha,
        catalog=catalog,
    )
    official_success, gate = dev10_success(
        plan,
        results,
        source_kind=expected_source,
        catalog=catalog,
        registration=registration,
    )
    policy, review = load_review(project, ordered, policy_spec, review_spec)
    return {
        "schema": SCHEMA,
        "data_role": "evaluation_only",
        "source_kind": expected_source,
        "final_statistics_eligible": False,
        "expert_eligible": False,
        "evaluation_batch_id": batch,
        "input_run_sha256": run_sha,
        "planned_routes": plan_routes,
        "routes_without_submitted_attempt": [
            route
            for route in plan_routes
            if route not in {item["route_id"] for item in results}
        ],
        "duplicate_input_rows": duplicates,
        "hard_failure_scope": HARD_TYPES,
        "frame_keys": {
            "sensor": list(CLOCK_KEYS),
            "encoded": [*CLOCK_KEYS, "pts", "pts_time_base"],
        },
        "attempts": results,
        "summary": {
            **batch_summary(results),
            "official_dev10_success_rate": official_success,
        },
        "official_dev10_gate": gate,
        "general_warning_evaluation": score_warning_reviews(results, policy, review),
    }


def write_report(project, directory, report):
    target_dir = project_source(project, directory)
    require(
        target_dir.name == "trigger-metrics"
        and target_dir.is_relative_to(project.resolve() / "CARLA/runs")
        and "sealed" not in target_dir.relative_to(project.resolve()).parts,
        "trigger metrics output must be separate under project CARLA/runs/…/trigger-metrics",
    )
    raw = (
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode()
    require(
        len(raw) <= MANIFEST_LIMIT,
        "trigger metrics artifact exceeds the report byte cap",
    )
    sha = hashlib.sha256(raw).hexdigest()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"metrics-{report['evaluation_batch_id']}-{sha}.json"
    with NamedTemporaryFile(dir=target_dir, prefix=".metrics-", delete=False) as handle:
        stage = Path(handle.name)
        try:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
            os.link(stage, target)
        finally:
            stage.unlink()
    sync_directory(target_dir)
    return {"path": str(target), "sha256": sha, "bytes": len(raw)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument(
        "--attempt",
        nargs=2,
        metavar=("BUNDLE", "SHA256"),
        action="append",
        required=True,
    )
    parser.add_argument("--allow-fixture", action="store_true")
    parser.add_argument("--matching-policy", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--human-reference", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--dev10-registration", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = evaluate_batch(
            args.project,
            args.attempt,
            allow_fixture=args.allow_fixture,
            policy_spec=args.matching_policy,
            review_spec=args.human_reference,
            dev10_registration_spec=args.dev10_registration,
        )
        destination = project_source(args.project, args.output_dir)
        require(
            all(
                not destination.is_relative_to(
                    project_source(args.project, Path(bundle))
                )
                and not project_source(args.project, Path(bundle)).is_relative_to(
                    destination
                )
                for bundle, _ in args.attempt
            ),
            "trigger metrics output must be separate from the sealed input",
        )
        print(
            json.dumps(
                write_report(args.project, destination, report), ensure_ascii=False
            )
        )
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
