"""Fixture-only entry point for encounter accounting and candidate-search boundaries."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from statistics import median

from phase6_ingest import PROJECT_ROOT, digest_text, directory, identifier, integer, json_object, read_file, require
from phase6_pool import json_bytes


SCHEMA = "phase6-context-input/v0.1-draft"
DEFINITION = "phase6-pre-event-metrics/v0.1-draft"
MAPPINGS = {"EXACT_MATCH", "FAMILY_MATCH", "APPROXIMATE_MATCH", "UNMAPPED", "INSUFFICIENT_METADATA"}
STATUSES = ("SUCCESS", "FAILURE", "UNRESOLVED", "NOT_EXPOSED", "NOT_REACHED", "UNCONFIRMED", "INVALID")
OBSERVED = {"SUCCESS", "FAILURE", "UNRESOLVED", "INVALID"}
RESOLVED = {"SUCCESS", "FAILURE"}
EXPOSURE_FLAGS = {"SUCCESS": (True, True), "FAILURE": (True, True), "UNRESOLVED": (True, True),
                  "INVALID": (True, False), "NOT_EXPOSED": (False, None), "NOT_REACHED": (False, None),
                  "UNCONFIRMED": (None, None)}
METRICS = {
    "ego_speed_xy_backward": ("m/s", "iso_global_rh", "world_xy_norm", 0),
    "relative_position_xy": ("m", "ego_iso_rh", "forward_x_left_y", 2),
    "headway_gap": ("m", "ego_iso_rh", "bumper_gap_forward_x", 0),
    "actor_center_ttc_proxy": ("s", "iso_global_rh", "planar_line_of_sight", 0),
    "footprint_ttc": ("s", "ego_iso_rh", "rotating_ego_actor_footprints", 0),
}
OBSERVATION_VIEWS = {"normal_view", "perturbated_view", "sim_world"}


def finite(value):
    return type(value) in (int, float) and isfinite(value)


def known_fact(fact):
    require(isinstance(fact, dict) and "value" in fact, "context or behavior fact missing")
    value = fact["value"]
    if value is None:
        require(isinstance(fact.get("missing_reason"), str) and fact["missing_reason"], "unknown fact lacks reason")
    else:
        require(isinstance(value, str) and value and isinstance(fact.get("source"), str) and fact["source"],
                "known fact lacks provenance")
    return value


def ego_xy_to_iso(xy, *, frame, axis, unit):
    require(isinstance(xy, (tuple, list)) and len(xy) == 2 and all(map(finite, xy)), "invalid XY")
    require(unit == "m" and (frame, axis) in {("ego_carla_lh", "forward_x_right_y"), ("ego_iso_rh", "forward_x_left_y")},
            "ego-local CARLA or ISO metre axes needed")
    return (xy[0], -xy[1] if frame == "ego_carla_lh" else xy[1])


def measurement_value(name, measurement, reference):
    require(name in METRICS and isinstance(measurement, dict), "unsupported pre-event metric")
    unit, frame, axis, dimensions = METRICS[name]
    require((measurement.get("unit"), measurement.get("coordinate_frame"), measurement.get("axis")) == (unit, frame, axis)
            and measurement.get("definition_version") == DEFINITION, "metric unit, coordinate axes or definition mismatch")
    require("value" in measurement, "metric value missing")
    value = measurement["value"]
    kind = measurement.get("time_kind")
    if value is None:
        require(kind == "unknown" and measurement.get("missing_reason"), "null metric lacks reason")
        return None
    if dimensions:
        require(isinstance(value, list) and len(value) == dimensions and all(map(finite, value)), "invalid metric vector")
    else:
        require(finite(value) and value >= 0, "invalid scalar metric")
    cutoff, observed, available = (reference.get("time_us"), measurement.get("observed_time_us"), measurement.get("available_time_us"))
    require(kind == "actual" and reference.get("time_kind") == "actual" and reference.get("basis") == "pre_event"
            and all(map(integer, (cutoff, observed, available))) and observed <= available <= cutoff
            and isinstance(measurement.get("source"), str) and measurement["source"],
            "metric lacks pre-event evidence or includes future observations")
    return value


def normalize_encounters(records, *, source_role):
    """Keep sampling identities distinct from exposure and encounter identities."""
    require(source_role in {"synthetic_evaluation", "sim_evaluation"}, "unsupported exposure source role")
    unique, encounter_owners, manifests = {}, {}, {}
    repeats = 0
    for row in records:
        require(row.get("source_role") == source_role and row.get("data_role") == "evaluation_only", "non-evaluation record in exposure input")
        run_key = tuple(identifier(row.get(field)) for field in ("evaluation_set_id", "evaluation_run_id", "attempt_id"))
        digest = digest_text(row.get("manifest_sha256"))
        require(manifests.setdefault(run_key, digest) == digest, "mixed manifests for one evaluation attempt")
        key = (*run_key, identifier(row.get("exposure_id")))
        state = row.get("status")
        require(state in STATUSES and type(row.get("planned")) is bool, "invalid exposure status or planned state")
        exposed, valid = EXPOSURE_FLAGS[state]
        require("actual_exposure" in row and row["actual_exposure"] is exposed
                and "valid_exposure" in row and row["valid_exposure"] is valid,
                "outcome disagrees with actual or valid exposure evidence")
        encounter = row.get("encounter_id")
        if state in OBSERVED:
            identity = (*run_key, identifier(encounter))
            require(encounter_owners.setdefault(identity, key) == key, "encounter identity linked to conflicting exposure IDs")
            require(integer(row.get("exposure_time_us")) and row.get("exposure_source"), "observed exposure has no occurrence evidence")
        else:
            require(encounter is None and row.get("exposure_time_us") is None and row.get("exposure_missing_reason"),
                    "unobserved exposure lacks null disposition")
        require(state in RESOLVED or row.get("outcome_missing_reason"), "unresolved outcome lacks reason")
        require(state not in RESOLVED or row.get("outcome_source"), "resolved exposure lacks outcome evidence")
        context = row.get("context")
        require(isinstance(context, dict) and context.get("mapping_state") in MAPPINGS, "context mapping evidence required")
        family = known_fact(context.get("scenario_family"))
        if "actor_class" in context:
            known_fact(context["actor_class"])
        if context["mapping_state"] in ("UNMAPPED", "INSUFFICIENT_METADATA"):
            require(family is None, "unverified scenario family")
        known_fact(row.get("required_behavior"))
        known_fact(row.get("observed_behavior"))
        reference = row.get("reference")
        metrics = row.get("metrics")
        require(isinstance(reference, dict) and isinstance(metrics, dict), "missing reference or metrics object")
        if reference.get("time_us") is None:
            require(reference.get("time_kind") == "unknown" and reference.get("missing_reason"), "missing reference needs a reason")
        else:
            require(integer(reference["time_us"]) and reference.get("time_kind") in ("actual", "estimated")
                    and reference.get("basis") == "pre_event" and reference.get("source"), "unverified reference definition")
            if state in OBSERVED:
                require(reference["time_us"] <= row["exposure_time_us"], "reference occurs after exposure")
        for name, metric in metrics.items():
            measurement_value(name, metric, reference)
        sample = row.get("sample")
        require(isinstance(sample, dict) and sample.get("sensor_view") in OBSERVATION_VIEWS
                and integer(sample.get("world_frame")), "sample must identify its frame and view")
        canonical = {name: value for name, value in row.items() if name != "sample"}
        if key in unique:
            require(unique[key] == canonical, "repeated frame or view has conflicting encounter evidence")
            repeats += 1
        else:
            unique[key] = canonical
    return list(unique.values()), repeats


def exposure_summary(encounters):
    statuses = Counter(row["status"] for row in encounters)
    numerator = statuses["FAILURE"]
    denominator = sum(statuses[state] for state in RESOLVED)
    return {
        "planned_exposures": sum(row["planned"] for row in encounters),
        "observed_exposures": sum(statuses[k] for k in OBSERVED),
        "valid_observed_exposures": sum(statuses[k] for k in OBSERVED - {"INVALID"}),
        "disposition_counts": {state: statuses[state] for state in STATUSES},
        "failure_rate": {"numerator": numerator, "denominator": denominator,
                         "value": numerator / denominator if denominator else None,
                         "status": "COMPUTED" if denominator else "NA", "na_reason": None if denominator else "NO_RESOLVED_VALID_EXPOSURE"},
    }


def fixture_distributions(encounters):
    out = {}
    eligible = [row for row in encounters if row["status"] in RESOLVED]
    for name, (unit, frame, axis, dimensions) in METRICS.items():
        if dimensions:
            continue
        present, absent = [], Counter()
        for row in eligible:
            metric = row["metrics"].get(name)
            if metric is None or metric["value"] is None:
                absent[metric["missing_reason"] if metric else "NOT_RECORDED"] += 1
            else:
                present.append(metric["value"])
        out[name] = {"definition_version": DEFINITION, "unit": unit, "coordinate_frame": frame, "axis": axis,
                     "denominator": len(eligible), "n": len(present), "missing": len(eligible) - len(present),
                     "missing_reasons": dict(absent), "median": median(present) if present else None,
                     "min": min(present) if present else None, "max": max(present) if present else None}
    return out


@dataclass(frozen=True)
class SearchBoundary:
    # Future caller supplies these separately attested inputs, never as candidate self-assertions.
    release_revision: str
    verified_scene_keys: dict
    excluded_log_keys: frozenset
    excluded_route_groups: frozenset
    excluded_artifact_hashes: frozenset
    overlap_proof_sha256: str | None = None


def eligible_candidates(rows, boundary):
    if boundary.overlap_proof_sha256 is None:
        return [], {"SPLIT_OR_OVERLAP_UNVERIFIED": len(rows)}
    digest_text(boundary.overlap_proof_sha256)
    selected, excluded = [], Counter()
    for row in rows:
        key = (row.get("dataset_revision"), row.get("logical_log_key"), row.get("sensor_view"), row.get("anchor_us"))
        proof = boundary.verified_scene_keys.get(key)
        if (row.get("source_role") != "official_lead_training" or key[0] != boundary.release_revision
                or row.get("evidence_scope") != "official_release" or row.get("is_synthetic") is not False):
            excluded["SOURCE_OR_REVISION_OUTSIDE_TRAINING"] += 1
        elif not row.get("logical_log_key") or not row.get("route_group") or not row.get("source_sha256"):
            excluded["OVERLAP_IDENTITY_UNKNOWN"] += 1
        elif (row["logical_log_key"] in boundary.excluded_log_keys or row["route_group"] in boundary.excluded_route_groups
              or row["source_sha256"] in boundary.excluded_artifact_hashes):
            excluded["EVALUATION_OR_HOLDOUT_OVERLAP"] += 1
        elif (not proof or proof.get("official_split") != "train" or not row.get("scene_id")
              or proof.get("scene_id") != row["scene_id"] or proof.get("source_sha256") != row["source_sha256"]
              or row.get("local_source_state") != "EXACT_ARROW_ROW" or key[2] not in OBSERVATION_VIEWS - {"sim_world"}
              or not integer(key[3])):
            excluded["NO_VERIFIED_OFFICIAL_SCENE_ADMISSION"] += 1
        else:
            digest_text(proof.get("split_roster_sha256"))
            digest_text(proof.get("admission_index_sha256"))
            digest_text(row["source_sha256"])
            selected.append(row)
    return selected, dict(excluded)


def rank_fixture(query, rows):
    """Categorical → explicit physical filters → evidence-aware distance → log diversity."""
    require(query.get("scope") == "synthetic_test", "ranking is enabled only for a marked fixture")
    constraints, targets = query["physical_ranges"], query["targets"]
    require(targets and all(name in METRICS and METRICS[name][-1] == 0
                            and finite(target["value"]) and finite(target["scale"]) and target["scale"] > 0
                            for name, target in targets.items()), "invalid fixture scale or target")
    require(all(name in METRICS and METRICS[name][-1] == 0 and len(bounds) == 2 and all(map(finite, bounds))
                and bounds[0] <= bounds[1] for name, bounds in constraints.items()), "invalid fixture physical filter")
    matches, excluded = [], Counter()
    for row in rows:
        require(row.get("scope") == "synthetic_test", "non-fixture candidate in ranking")
        if any(row["categories"].get(key) != expected for key, expected in query["categories"].items()):
            excluded["CATEGORY_NOT_CONFIRMED"] += 1
            continue
        values = {name: measurement_value(name, row["metrics"][name], row["reference"]) if name in row["metrics"] else None
                  for name in constraints.keys() | targets.keys()}
        if any(values[name] is None or not bounds[0] <= values[name] <= bounds[1] for name, bounds in constraints.items()):
            excluded["PHYSICAL_FILTER_MISSING_OR_NOT_MET"] += 1
            continue
        comparable = {name: abs(values[name] - target["value"]) / target["scale"] for name, target in targets.items()
                      if values[name] is not None}
        distance = sum(comparable.values()) / len(comparable) if comparable else None
        matches.append({"logical_log_key": row["logical_log_key"], "scene_id": row["scene_id"],
                        "distance": distance, "comparable": comparable,
                        "missing_comparisons": sorted(targets.keys() - comparable.keys())})
    matches.sort(key=lambda row: (len(row["missing_comparisons"]), float("inf") if row["distance"] is None else row["distance"],
                                  row["logical_log_key"], row["scene_id"]))
    distinct = {}
    for row in matches:
        distinct.setdefault(row["logical_log_key"], row)
    excluded["REPEATED_LOG_FOR_DIVERSITY"] = len(matches) - len(distinct)
    return {"matches": list(distinct.values()), "excluded": dict(excluded), "independent_encounter_count": None}


def analyze_fixture(fixture):
    require(fixture.get("scope") == "synthetic_test" and fixture.get("schema_version") == SCHEMA
            and fixture.get("statistics_eligible") is False, "only explicit non-research fixtures may be analyzed")
    encounters, repeats = normalize_encounters(fixture["exposures"], source_role="synthetic_evaluation")
    groups = defaultdict(list)
    for row in encounters:
        groups[known_fact(row["context"]["scenario_family"])].append(row)
    return {"scope": "synthetic_test", "statistics_eligible": False, "schema_version": SCHEMA,
            "unit_of_analysis": "evaluation_run_attempt_exposure", "duplicate_sample_rows_collapsed": repeats,
            "overall": exposure_summary(encounters),
            "by_scenario_family": [{"scenario_family": key, **exposure_summary(group)} for key, group in
                                   sorted(groups.items(), key=lambda item: item[0] or "")],
            "resolved_exposure_measurements": fixture_distributions(encounters),
            "search": rank_fixture(fixture["query"], fixture["candidates"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    options = parser.parse_args()
    try:
        path = options.fixture.absolute()
        require(path.is_relative_to(PROJECT_ROOT), "analysis input outside the approved project")
        with directory(path.parent) as fd:
            fixture = json_object(read_file(fd, path.name))
        print(json_bytes(analyze_fixture(fixture)).decode(), end="")
    except (ValueError, OSError, KeyError, TypeError, OverflowError) as error:
        parser.exit(1, f"Fixture analysis failed: {error}\n")


if __name__ == "__main__":
    main()
