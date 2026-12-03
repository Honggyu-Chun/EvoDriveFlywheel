"""Read-only event and causal evidence selection for Phase 6 diagnosis."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from phase6_export import (
    INFRACTIONS,
    MANIFEST_LIMIT,
    OFFICIAL,
    SMALL_JSON,
    fingerprint,
    inspect,
    project_source,
    read_file,
    read_json,
    sync_directory,
)
from phase6_export_validation import IDENTITY, digest, integer, require, rows
from phase6_stop_provenance import lane_fact, velocity_fact


OUTCOME = "outcome.json"
EVENTS = "phase6/official_events.jsonl"
OBSERVATIONS = "phase6/observations.jsonl"
PREDICTIONS = "phase6/predictions.jsonl"
CONTROLS = "phase6/controls.jsonl"
CLOCK_FIELDS = ("world_frame", "simulation_time_us", "route_time_us")
CPU_SOURCE = "cpu_contract_fixture"
NATIVE_SOURCE = "carla_evaluation"
CPU_TRACE = "phase6-diagnostic-input-trace/cpu-v1"
CPU_RULES = "phase6-diagnostic-rules/cpu-v1"
NATIVE_RULES = "phase6-diagnostic-rules/carla-v1"


@dataclass(frozen=True)
class SealedAttempt:
    path: Path
    sha256: str
    manifest: dict
    outcome: dict

    @classmethod
    def open(cls, project, path, sha256, *, allow_fixture=False):
        path = project_source(project, path)
        manifest, _ = inspect(path, sha256, allow_fixture=allow_fixture)
        outcome, raw = read_json(path / OUTCOME)
        require(
            hashlib.sha256(raw).hexdigest() == manifest["files"][OUTCOME]["sha256"],
            "sealed outcome changed during diagnosis admission",
        )
        return cls(path, sha256, manifest, outcome)

    @property
    def identity(self):
        return {field: self.manifest[field] for field in IDENTITY}

    @property
    def source_kind(self):
        return self.manifest["source_kind"]

    def journal(self, name):
        return rows(self.path / name) if name in self.manifest["files"] else iter(())

    def reference(self, name, *, time=None, actor_id=None, **ids):
        return {
            "file": name,
            "file_sha256": self.manifest["files"][name]["sha256"],
            **(time if time is not None else dict.fromkeys(CLOCK_FIELDS)),
            "actor_id": actor_id,
            **ids,
        }

    def research_exclusion(self):
        if self.outcome["state"] in ("infrastructure_error", "interrupted"):
            return "evaluator_incomplete"
        if self.source_kind == CPU_SOURCE:
            return CPU_SOURCE
        return self.manifest["statistics"]["final_exclusion_reason"]

    def check_diagnosis(self):
        require(
            self.outcome["state"] in ("completed", "driving_failed")
            and OFFICIAL in self.manifest["files"],
            "incomplete or infrastructure-only Attempt is excluded from diagnosis",
        )
        require(
            self.source_kind == CPU_SOURCE
            or (
                self.source_kind == NATIVE_SOURCE
                and self.manifest["statistics"]["official_route_result_eligible"]
                is True
            ),
            "diagnosis requires a verified official CARLA Attempt or an explicit CPU fixture",
        )

    def check_fixture_diagnosis(self):
        self.check_diagnosis()
        require(
            self.source_kind == CPU_SOURCE,
            "diagnosis foundation is enabled only for explicitly allowed CPU fixtures",
        )

    def recheck_sources(self, names):
        """Recheck the seal and journals consumed after the full initial inspection."""
        require(
            fingerprint(self.path / "manifest.json", MANIFEST_LIMIT)["sha256"]
            == self.sha256,
            "source manifest changed during diagnosis",
        )
        files = self.manifest["files"]
        for name in names:
            if name not in files:
                continue
            entry = files[name]
            actual = fingerprint(self.path / name, entry["bytes"])
            require(
                actual == {field: entry[field] for field in ("bytes", "sha256")},
                f"sealed diagnostic source changed: {name}",
            )


def source_clock(row, prefix=""):
    return {key: row.get(prefix + key) for key in CLOCK_FIELDS}


def known_clock(value):
    return all(integer(value[key]) for key in CLOCK_FIELDS)


def strictly_before(candidate, occurrence):
    return (
        known_clock(candidate)
        and known_clock(occurrence)
        and candidate["world_frame"] < occurrence["world_frame"]
        and candidate["simulation_time_us"] < occurrence["simulation_time_us"]
        and candidate["route_time_us"] <= occurrence["route_time_us"]
    )


def official_event(attempt, event_id):
    """Bind a native Event to its official result without guessing occurrence."""
    attempt.check_diagnosis()
    selected, anchors = None, set()
    for row in attempt.journal(EVENTS):
        if row["event_id"] != event_id:
            continue
        if selected is not None:
            require(
                all(
                    selected.get(key) == row.get(key)
                    for key in (
                        "event_type",
                        "criterion",
                        "actor_id",
                        "criterion_subject_id",
                    )
                ),
                "native Event revisions disagree on cause attribution identity",
            )
        occurred = source_clock(row, "occurred_")
        if known_clock(occurred):
            anchors.add(tuple(occurred[key] for key in CLOCK_FIELDS))
        selected = row
    require(selected is not None, "Event ID absent from sealed native journal")
    require(len(anchors) <= 1, "native Event revisions disagree on occurrence")
    row = selected
    event_type = row["event_type"]
    official_label = INFRACTIONS.get(event_type)
    messages = attempt.outcome["official_record"].get("infractions", {})
    category = attempt.manifest["telemetry"]["official_event_audit"].get("counts", {})
    payload = row.get("payload")
    message = payload.get("message") if isinstance(payload, dict) else None
    corroborated = (
        official_label is not None
        and isinstance(message, str)
        and message in messages.get(official_label, ())
        and category.get(official_label, {}).get("messages_match") is True
    )
    occurred = source_clock(row, "occurred_")
    return {
        "row": row,
        "occurred": occurred if known_clock(occurred) else None,
        "first_seen": source_clock(row, "first_seen_"),
        "official_file": attempt.reference(OFFICIAL, infraction=official_label),
        "native_event": attempt.reference(
            EVENTS,
            time=source_clock(row),
            actor_id=row.get("actor_id"),
            event_id=row["event_id"],
            revision=row["revision"],
        ),
        "official_corroborated": corroborated,
    }


def causal_frame(attempt, event, world_frame):
    """Find controls actually applied at one pre-occurrence observation frame."""
    require(integer(world_frame), "evaluation frame must be a nonnegative integer")
    if event["occurred"] is None:
        return {"reason": "native_occurrence_clock_unavailable"}
    observed = next(
        (
            row
            for row in attempt.journal(OBSERVATIONS)
            if row["world_frame"] == world_frame
        ),
        None,
    )
    if observed is None:
        return {"reason": "evaluation_frame_missing_from_attempt"}
    when = source_clock(observed)
    if not strictly_before(when, event["occurred"]):
        return {"reason": "evaluation_frame_not_strictly_before_occurrence"}
    velocity = (observed.get("ego_pose") or {}).get("snapshot_velocity")
    subject = event["row"].get("criterion_subject_id")
    if (
        velocity is not None
        and subject is not None
        and velocity["ego_actor_id"] != subject
    ):
        return {"reason": "observation_ego_and_native_criterion_subject_differ"}
    applications = [
        row
        for row in attempt.journal(CONTROLS)
        if row["record_kind"] == "applied" and row["world_frame"] == world_frame
    ]
    result = {"observation": observed, "control": None, "prediction": None}
    if len(applications) != 1:
        return {**result, "reason": "no_unique_applied_control_at_evaluation_frame"}
    control = applications[0]
    result["control"] = control
    identifier = control["prediction_id"]
    if identifier is None:
        return {**result, "reason": "actual_control_prediction_reference_missing"}
    prediction = next(
        (
            row
            for row in attempt.journal(PREDICTIONS)
            if row["prediction_id"] == identifier
        ),
        None,
    )
    if prediction is None or not (
        prediction["generated_monotonic_time_ns"]
        <= control["generated_monotonic_time_ns"]
        <= control["applied_monotonic_time_ns"]
    ):
        return {**result, "reason": "applied_prediction_or_monotonic_order_unverified"}
    return {**result, "prediction": prediction, "reason": None}


def causal_measurements(attempt, event, selected):
    """Collect measured quantities with original references for later rules."""
    quantities = []
    observed = selected.get("observation")
    if observed is None:
        return quantities
    when = source_clock(observed)
    subject = event["row"].get("criterion_subject_id")
    speed = velocity_fact(observed)
    lane = lane_fact(observed)
    actor = speed.get("sample", {}).get("ego_actor_id")
    subject = actor if subject is None else subject
    obs_ref = attempt.reference(
        OBSERVATIONS,
        time=when,
        actor_id=subject,
        observation_id=observed["observation_id"],
    )

    def record(quantity, value, unit, source):
        quantities.append(
            {"quantity": quantity, "value": value, "unit": unit, "source": source}
        )

    if speed["state"] == "OBSERVED":
        record("ego_snapshot_speed", speed["value"], "m/s", obs_ref)
    if lane["state"] == "OBSERVED":
        record("ego_driving_waypoint", lane["value"], "OpenDRIVE identifiers", obs_ref)
    control = selected["control"]
    prediction = selected["prediction"]
    if control is not None:
        control_ref = attempt.reference(
            CONTROLS,
            time=when,
            actor_id=subject,
            control_id=control["control_id"],
            prediction_id=control["prediction_id"],
            observation_id=observed["observation_id"],
            applied_monotonic_time_ns=control["applied_monotonic_time_ns"],
        )
        values = [
            (
                "applied_brake",
                (control["applied"] or {}).get("brake"),
                "normalized_0_to_1",
            ),
        ]
        if prediction is not None:
            values += [
                (
                    "actual_controller_target_speed",
                    control["reference"].get("target_speed_mps"),
                    "m/s",
                ),
                ("actual_prediction_age", control["prediction_age_us"], "us"),
            ]
        for quantity, value, unit in values:
            if type(value) in (float, int) and math.isfinite(value):
                record(quantity, value, unit, control_ref)
    if prediction is not None:
        raw_speed = prediction["planning"].get("raw_target_speed_mps")
        if type(raw_speed) in (int, float) and math.isfinite(raw_speed):
            generated = source_clock(prediction, "generated_")
            generated["world_frame"] = prediction["world_frame"]
            record(
                "applied_prediction_raw_target_speed",
                raw_speed,
                "m/s",
                attempt.reference(
                    PREDICTIONS,
                    time=generated,
                    actor_id=subject,
                    prediction_id=prediction["prediction_id"],
                    observation_id=prediction["observation_id"],
                ),
            )
    return quantities


def unapplied_prediction_counterexample(attempt, event, selected):
    applied = selected.get("prediction")
    if applied is None:
        return None
    world_frame = selected["observation"]["world_frame"]
    if applied["world_frame"] == world_frame:
        return None
    unused = next(
        (
            row
            for row in attempt.journal(PREDICTIONS)
            if row["world_frame"] == world_frame
        ),
        None,
    )
    if unused is None:
        return None
    when = source_clock(unused, "generated_")
    when["world_frame"] = world_frame
    control = selected["control"]
    actor = event["row"].get("criterion_subject_id")
    return {
        "fact": "same_frame_prediction_did_not_supply_actual_control",
        "unused_prediction": attempt.reference(
            PREDICTIONS,
            time=when,
            actor_id=actor,
            prediction_id=unused["prediction_id"],
            observation_id=unused["observation_id"],
        ),
        "applied_control": attempt.reference(
            CONTROLS,
            time=source_clock(control),
            actor_id=actor,
            control_id=control["control_id"],
            prediction_id=control["prediction_id"],
        ),
    }


def input_trace(attempt, event_id, world_frame):
    attempt.check_fixture_diagnosis()
    event = official_event(attempt, event_id)
    selected = causal_frame(attempt, event, world_frame)
    counterexample = unapplied_prediction_counterexample(attempt, event, selected)
    return {
        "schema": CPU_TRACE,
        "data_role": "evaluation_only",
        "source_kind": attempt.manifest["source_kind"],
        "input_manifest_sha256": attempt.sha256,
        **attempt.identity,
        "event_id": event_id,
        "event_type": event["row"]["event_type"],
        "official_corroborated": event["official_corroborated"],
        "native_occurrence": event["occurred"],
        "native_occurrence_missing_reason": event["row"].get(
            "occurred_time_missing_reason"
        ),
        "first_seen": event["first_seen"],
        "criterion_subject_id": event["row"].get("criterion_subject_id"),
        "native_event": event["native_event"],
        "official_file": event["official_file"],
        "requested_world_frame": world_frame,
        "causal_input_reason": selected["reason"],
        "measurements": causal_measurements(attempt, event, selected),
        "counterevidence": [counterexample] if counterexample is not None else [],
        "statistics_exclusion": attempt.research_exclusion(),
    }


def diagnostic_bytes(trace):
    raw = (
        json.dumps(trace, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode()
    require(len(raw) <= SMALL_JSON, "diagnosis exceeds the JSON artifact size cap")
    return raw


def verify_report(project, attempt, path, expected_sha, report):
    attempt.check_diagnosis()
    path = project_source(project, path)
    require(
        not path.is_relative_to(attempt.path),
        "diagnosis must be outside the sealed Attempt",
    )
    with read_file(path, SMALL_JSON) as (handle, _):
        raw = handle.read(SMALL_JSON + 1)
    require(
        hashlib.sha256(raw).hexdigest() == digest(expected_sha),
        "diagnosis SHA-256 mismatch",
    )
    require(
        raw == diagnostic_bytes(report),
        "diagnosis differs from the rule result for this seal, Event or World Frame",
    )


def publish_trace(project, attempt, directory, trace):
    attempt.check_diagnosis()
    directory = project_source(project, directory)
    require(
        directory.name == "diagnostics"
        and not directory.is_relative_to(attempt.path)
        and not attempt.path.is_relative_to(directory),
        "diagnostics output must be separate from the sealed Attempt",
    )
    require(
        trace.get("source_kind") == attempt.source_kind
        and trace.get("input_manifest_sha256") == attempt.sha256
        and all(trace.get(key) == value for key, value in attempt.identity.items()),
        "diagnosis source or sealed Attempt identity mismatch",
    )
    schema = trace.get("schema")
    key = [attempt.sha256, trace["event_id"], trace["requested_world_frame"]]
    if attempt.source_kind == NATIVE_SOURCE:
        require(
            schema == NATIVE_RULES
            and "case_sha256" in trace
            and trace["case_sha256"] is None
            and directory.is_relative_to(project.resolve() / "CARLA" / "runs"),
            "native diagnosis requires a CARLA report without a CPU case in project CARLA/runs",
        )
        prefix = "diagnosis"
        key += [schema, trace["rule_set_version"]]
    elif schema == CPU_RULES:
        prefix = "diagnosis"
        key += [trace["case_sha256"], trace["rule_set_version"]]
    else:
        require(
            schema == CPU_TRACE,
            "unsupported diagnostic output schema",
        )
        prefix = "causal-inputs"
    directory.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    target = directory / f"{prefix}-{name}.json"
    raw = diagnostic_bytes(trace)
    with NamedTemporaryFile(
        dir=directory, prefix=".diagnostic-", delete=False
    ) as handle:
        stage = Path(handle.name)
        try:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
            os.link(stage, target)
        finally:
            stage.unlink()
    sync_directory(directory)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--event-id")
    parser.add_argument("--world-frame", type=int)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--allow-fixture", action="store_true")
    args = parser.parse_args()
    try:
        attempt = SealedAttempt.open(
            args.project,
            args.bundle,
            args.manifest_sha256,
            allow_fixture=args.allow_fixture,
        )
        if (
            args.event_id is None
            and args.world_frame is None
            and args.output_dir is None
        ):
            # An archive can be checked for exclusion without evaluating any event.
            print(
                json.dumps(
                    {
                        **attempt.identity,
                        "manifest_sha256": attempt.sha256,
                        "source_kind": attempt.manifest["source_kind"],
                        "attempt_status": attempt.outcome["state"],
                        "research_exclusion": attempt.research_exclusion(),
                        "statistics": attempt.manifest["statistics"],
                    }
                )
            )
            return
        require(
            args.event_id is not None
            and args.world_frame is not None
            and args.output_dir is not None,
            "--event-id, --world-frame and --output-dir are required together for a CPU trace",
        )
        item = input_trace(attempt, args.event_id, args.world_frame)
        print(publish_trace(args.project, attempt, args.output_dir, item))
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
