"""Small synthetic input for the exposure and search boundary tests."""

from copy import deepcopy
import json

from phase6_analysis import DEFINITION, EXPOSURE_FLAGS, METRICS, SCHEMA


REFERENCE = {"time_us": 1_000_000, "time_kind": "actual", "basis": "pre_event", "source": "fixture causal time"}


def known(value):
    return {"value": value, "source": "fixture fact"} if value is not None else {"value": None, "missing_reason": "fixture has no evidence"}


def metric(name, value):
    unit, frame, axis, _ = METRICS[name]
    base = {"unit": unit, "coordinate_frame": frame, "axis": axis, "definition_version": DEFINITION, "value": value}
    if value is None:
        return base | {"time_kind": "unknown", "missing_reason": "FIXTURE_NOT_OBSERVED"}
    return base | {"time_kind": "actual", "observed_time_us": 950_000, "available_time_us": 975_000, "source": "fixture measurements"}


def exposure(number, state, *, family="pedestrian_crossing", attempt="attempt-1", speed=None):
    observed, valid = EXPOSURE_FLAGS[state]
    return {"source_role": "synthetic_evaluation", "data_role": "evaluation_only", "evaluation_set_id": "fixture-set",
            "evaluation_run_id": "fixture-run", "attempt_id": attempt, "manifest_sha256": "a" * 64,
            "exposure_id": f"exposure-{number}", "encounter_id": f"encounter-{number}" if observed else None,
            "status": state, "planned": True, "actual_exposure": observed, "valid_exposure": valid,
            "exposure_time_us": 1_100_000 if observed else None,
            "exposure_source": "fixture event trace" if observed else None,
            "exposure_missing_reason": None if observed else "fixture has no qualifying event",
            "outcome_source": "fixture outcome trace" if state in ("FAILURE", "SUCCESS") else None,
            "outcome_missing_reason": None if state in ("FAILURE", "SUCCESS") else "fixture has no viable outcome",
            "context": {"scenario_family": known(family), "actor_class": known("pedestrian" if family else None),
                        "mapping_state": "FAMILY_MATCH" if family else "INSUFFICIENT_METADATA"},
            "required_behavior": known("yield" if family else None),
            "observed_behavior": known("stop" if state == "SUCCESS" else None),
            "reference": deepcopy(REFERENCE) if observed else {"time_us": None, "time_kind": "unknown",
                                                               "basis": None, "missing_reason": "no observed event"},
            "metrics": {"ego_speed_xy_backward": metric("ego_speed_xy_backward", speed),
                        "relative_position_xy": metric("relative_position_xy", [6.0, -1.5] if observed else None)},
            "sample": {"world_frame": 50, "sensor_view": "normal_view"}}


def candidate(log, scene, speed, gap, *, family="pedestrian_crossing"):
    return {"scope": "synthetic_test", "logical_log_key": log, "scene_id": scene,
            "categories": {"scenario_family": family, "required_behavior": "yield"},
            "reference": deepcopy(REFERENCE),
            "metrics": {"ego_speed_xy_backward": metric("ego_speed_xy_backward", speed), "headway_gap": metric("headway_gap", gap)}}


def fixture():
    rows = [exposure(1, "FAILURE", speed=6.0), exposure(2, "SUCCESS", speed=4.0),
            exposure(2, "SUCCESS", attempt="attempt-2"), exposure(3, "UNRESOLVED", family="cut_in"),
            exposure(4, "NOT_EXPOSED", family="cut_in"), exposure(5, "NOT_REACHED", family="blocked_intersection"),
            exposure(6, "UNCONFIRMED", family=None), exposure(7, "INVALID", family="blocked_intersection")]
    for frame, view in ((51, "normal_view"), (50, "perturbated_view"), (51, "perturbated_view")):
        repeated = deepcopy(rows[0])
        repeated["sample"] = {"world_frame": frame, "sensor_view": view}
        rows.append(repeated)
    return {"scope": "synthetic_test", "statistics_eligible": False, "schema_version": SCHEMA,
            "exposures": rows,
            "query": {"scope": "synthetic_test", "categories": {"scenario_family": "pedestrian_crossing", "required_behavior": "yield"},
                      "physical_ranges": {"ego_speed_xy_backward": [2, 8]},
                      "targets": {"ego_speed_xy_backward": {"value": 5, "scale": 2}, "headway_gap": {"value": 10, "scale": 5}}},
            "candidates": [candidate("log-a", "scene-1", 5, 10), candidate("log-a", "scene-2", 5, 11),
                           candidate("log-b", "scene-3", 5, None), candidate("log-c", "scene-4", 6, 10),
                           candidate("log-d", "scene-5", 5, 10, family="cut_in"),
                           candidate("log-e", "scene-6", None, 10)]}


if __name__ == "__main__":
    print(json.dumps(fixture(), indent=2, allow_nan=False))
