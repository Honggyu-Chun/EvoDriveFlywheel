"""Review Level C evidence from a sealed Attempt without changing the evaluator."""

import argparse
from collections import defaultdict
import hashlib
from pathlib import Path
from xml.etree import ElementTree

from phase6_diagnostic_inputs import (
    CPU_SOURCE,
    EVENTS,
    NATIVE_SOURCE,
    OBSERVATIONS,
    OFFICIAL,
    SealedAttempt,
    diagnostic_bytes,
    strictly_before,
    source_clock,
)
from phase6_diagnostic_native import vector3
from phase6_eval import ROUTES
from phase6_export import SMALL_JSON, project_source, read_file, read_json
from phase6_export_validation import integer, key, require
from phase6_trigger_metrics import official_inventory


SCHEMA = "phase6-level-c-review/v1"
EXPOSURES = "phase6/exposures.jsonl"
ACTIVATION_SOURCE = "ScenarioRunner route_var blackboard"
FAMILIES = {
    "ParkingCrossingPedestrian": {
        "role": "walker",
        "behavior": "KeepVelocity:AdversaryCrossing",
        "completion": "DriveDistance:EndCondition",
        "event": "COLLISION_PEDESTRIAN",
    },
    "StaticCutIn": {
        "role": "cut_in_vehicle",
        "behavior": "CutIn",
        "completion": "cut_in_movement_sequence_completed",
        "event": "COLLISION_VEHICLE",
    },
}


def stage(value, *, source=None, reason=None):
    return {"value": value, "source": source, "reason": reason}


def planned_scenarios(project, attempt, route_xml):
    plan, _ = read_json(attempt.path / "run.json")
    route = next(
        row for row in plan["routes"] if row["route"] == attempt.identity["route_id"]
    )
    canonical = Path("TFv6/lead") / ROUTES / f"{route['route']}.xml"
    with read_file(project_source(project, route_xml), SMALL_JSON) as (handle, size):
        raw = handle.read(size + 1)
    digest = hashlib.sha256(raw).hexdigest()
    require(digest == route["xml_sha256"], "Route XML differs from sealed Run")
    root = ElementTree.fromstring(raw)
    nodes = root.findall("route")
    require(
        root.tag == "routes"
        and len(nodes) == 1
        and nodes[0].get("id") == str(route["route"])
        and nodes[0].get("town") == route["town"],
        "Route XML does not bind to this Attempt",
    )
    scenarios = {}
    for index, node in enumerate(nodes[0].findall("scenarios/scenario"), 1):
        identifier = f"scenario:{index}"
        scenarios[identifier] = {
            "scenario_id": identifier,
            "name": node.attrib["name"],
            "type": node.attrib["type"],
            "trigger_point": node.find("trigger_point").attrib,
            "xml_parameters": {
                child.tag: child.attrib["value"]
                for child in node
                if "value" in child.attrib
            },
            "route_var_expected_if_instantiated": f"ScenarioRouteNumber{index - 1}",
            "source": {
                "file": canonical.as_posix(),
                "file_sha256": digest,
                "xml_index": index,
            },
        }
    return scenarios


def scoped_rows(attempt, plans):
    observed = {row["world_frame"]: row for row in attempt.journal(OBSERVATIONS)}
    grouped = defaultdict(dict)
    for row in attempt.journal(EXPOSURES):
        plan = plans.get(row["scenario_id"])
        require(
            plan is not None
            and row["planned"] is True
            and (row["scenario_name"], row["scenario_type"])
            == (plan["name"], plan["type"])
            and source_clock(row) == source_clock(observed.get(row["world_frame"], {})),
            "Exposure row does not match the XML scenario and World clock",
        )
        grouped[row["scenario_id"]][row["world_frame"]] = row
    return observed, grouped


def original_official(attempt):
    state = attempt.outcome["state"]
    if (
        state not in ("completed", "driving_failed")
        or OFFICIAL not in attempt.manifest["files"]
    ):
        return {
            "state": state,
            "status": None,
            "reason": attempt.outcome.get("reason"),
            "source": attempt.reference("outcome.json"),
            "events": [],
            "unpaired": [],
        }
    attempt.check_diagnosis()
    inventory = official_inventory(attempt, {}, False)
    criteria = {row["event_id"]: row["criterion"] for row in attempt.journal(EVENTS)}
    return {
        "state": state,
        "status": attempt.outcome["official_record"]["status"],
        "reason": None,
        "source": attempt.reference(OFFICIAL),
        "events": [
            {
                **event,
                "criterion": criteria[event["event_id"]],
                "source": attempt.reference(
                    EVENTS,
                    time=event["first_seen"],
                    event_id=event["event_id"],
                    actor_id=event["actor_id"],
                ),
            }
            for event in inventory["events"]
        ],
        "unpaired": inventory["groups"],
        "other_official_infraction_counts": inventory.get(
            "unmapped_official_counts", {}
        ),
    }


def evidence(row):
    value = row.get("evidence")
    return value if isinstance(value, dict) else {}


def alive(row):
    return evidence(row).get("actor_ids_alive", [])


def active(row):
    return (
        row.get("actual_active") is True
        and evidence(row).get("activation_source") == ACTIVATION_SOURCE
    )


def native_scenario(attempt, plan, rows):
    identifier = plan["scenario_id"]

    def reference(row):
        return attempt.reference(
            EXPOSURES,
            time=source_clock(row),
            scenario_id=identifier,
            monotonic_time_ns=row["monotonic_time_ns"],
        )

    spawn_refs = {}
    first_activation = None
    first_inactive_after_activation = None
    for row in rows.values():
        for actor in alive(row):
            if actor not in spawn_refs:
                spawn_refs[actor] = reference(row)
        if first_activation is None and active(row):
            first_activation = reference(row)
        if (
            first_activation is not None
            and first_inactive_after_activation is None
            and row["actual_active"] is False
            and evidence(row).get("activation_source") == ACTIVATION_SOURCE
        ):
            first_inactive_after_activation = reference(row)
    last = next(reversed(rows.values())) if rows else None
    unexposed = (
        first_activation is None
        and last is not None
        and last["actual_active"] is False
        and last["exposed"] is False
        and last["outcome"] == "unexposed"
        and evidence(last).get("activation_source") == ACTIVATION_SOURCE
        and attempt.manifest["telemetry"]["state"] == "complete"
    )
    return {
        "plan": plan,
        "planned": stage(True, source=plan["source"]),
        "spawned": stage(
            True if spawn_refs else None,
            source=[
                {**ref, "actor_id": actor} for actor, ref in sorted(spawn_refs.items())
            ]
            or None,
            reason=None if spawn_refs else "no_alive_scenario_actor_was_observed",
        ),
        "activated": stage(
            True if first_activation else False if unexposed else None,
            source=first_activation or (reference(last) if unexposed else None),
            reason=None
            if first_activation or unexposed
            else "route_var_activation_not_confirmed",
        ),
        "first_inactive_after_activation": first_inactive_after_activation,
        "last_producer_sample": (
            {
                "source": reference(last),
                "actual_active": last["actual_active"],
                "exposed": last["exposed"],
                "valid": last["valid"],
                "outcome": last["outcome"],
                "scenario_runner_status": evidence(last).get("scenario_runner_status"),
            }
            if last
            else None
        ),
        "actor_id": None,
        "behavior_started": stage(
            None, reason="inner_trigger_and_behavior_node_not_recorded"
        ),
        "actor_moved": stage(
            None, reason="controlled_scenario_actor_snapshot_motion_not_recorded"
        ),
        "interaction_relevant": stage(
            None, reason="same_actor_inner_trigger_and_actual_motion_required"
        ),
        "ego_exposed": stage(
            False if unexposed else None,
            source=reference(last) if unexposed else None,
            reason=None
            if unexposed
            else "ego_and_scenario_actor_conflict_geometry_unverified",
        ),
        "valid": stage(None, reason="scenario_specific_exposure_validity_unverified"),
        "resolved": stage(
            None, reason="behavior_exit_and_ego_conflict_clearance_unverified"
        ),
        "failed": stage(None, reason="no_official_failure_bound_to_verified_exposure"),
        "outcome": "unexposed" if unexposed else "unconfirmed",
    }


def apply_cpu_facts(report, facts, observed, rows, official):
    """Exercise a future evidence path with explicit, test-only observations."""
    family = FAMILIES[report["plan"]["type"]]
    actor, ego = facts["actor_id"], facts["ego_actor_id"]
    require(
        integer(actor)
        and integer(ego)
        and actor != ego
        and facts["role"] == family["role"],
        "fixture Scenario Actor or Ego role mismatch",
    )

    def anchor(fact, *, on_actor=True):
        when = source_clock(fact)
        frame = when["world_frame"]
        observation = observed.get(frame, {})
        require(
            integer(frame) and source_clock(observation) == when,
            "fixture World clock mismatch",
        )
        snapshot = (observation.get("ego_pose") or {}).get("snapshot_velocity") or {}
        require(
            source_clock(snapshot) == when and snapshot.get("ego_actor_id") == ego,
            "fixture Ego Actor does not match the sealed observation",
        )
        if on_actor:
            sample = rows.get(frame, {})
            require(
                active(sample) and actor in alive(sample),
                "fixture Actor not alive in active scenario at World Frame",
            )
        return {
            "kind": "cpu_contract_fixture",
            "scenario_id": report["plan"]["scenario_id"],
            "actor_id": actor,
            "ego_actor_id": ego,
            "observation_id": observation["observation_id"],
            "monotonic_time_ns": fact.get("monotonic_time_ns"),
            **when,
        }

    start = facts["start"]
    started = anchor(start)
    require(
        start["behavior"] == family["behavior"]
        and start["ego_trigger"]
        in ("InTimeToArrivalToLocation", "InTriggerDistanceToLocation"),
        "fixture inner trigger or behavior identity mismatch",
    )
    report["actor_id"] = actor
    report["behavior_started"] = stage(True, source=started)
    movement = facts.get("movement")
    if movement is None:
        require(
            "exposure" not in facts and "completion" not in facts,
            "fixture exposure lacks motion evidence",
        )
        return
    before, after = movement
    origin, moved = anchor(before), anchor(after)
    require(
        (
            source_clock(started) == source_clock(origin)
            or strictly_before(started, origin)
        )
        and strictly_before(origin, moved)
        and moved["world_frame"] == origin["world_frame"] + 1
        and all(
            p["frame"] == "carla_world"
            and p["teleported"] is False
            and vector3(p["xyz_m"])
            for p in movement
        ),
        "fixture motion clock, coordinate frame or teleport evidence invalid",
    )
    motion_source = {
        "from": {**origin, "xyz_m": before["xyz_m"]},
        "to": {**moved, "xyz_m": after["xyz_m"]},
        "frame": "carla_world",
        "unit": "m",
    }
    changed = before["xyz_m"][:2] != after["xyz_m"][:2]
    report["actor_moved"] = stage(changed, source=motion_source)
    if not changed:
        require(
            "exposure" not in facts and "completion" not in facts,
            "fixture exposure lacks motion evidence",
        )
        return
    report["interaction_relevant"] = stage(
        True, source={"trigger": started, "movement": motion_source}
    )
    exposure = facts.get("exposure")
    if exposure is None:
        require("completion" not in facts, "fixture completion lacks exposure")
        return
    exposed = anchor(exposure)
    require(
        (
            source_clock(moved) == source_clock(exposed)
            or strictly_before(moved, exposed)
        )
        and exposure["ego_and_actor_in_same_conflict"] is True
        and type(exposure["valid"]) is bool,
        "fixture lacks same-Actor Ego interaction or exposure clock order",
    )
    report["ego_exposed"] = stage(True, source=exposed)
    report["valid"] = stage(
        exposure["valid"],
        source=exposed,
        reason=None if exposure["valid"] else key(exposure["invalid_reason"]),
    )
    if not exposure["valid"]:
        report["outcome"] = "invalid"
        require("completion" not in facts, "fixture completion lacks valid exposure")
        return
    complete = facts.get("completion")
    ended = anchor(complete, on_actor=False) if complete is not None else None
    if ended:
        require(
            strictly_before(exposed, ended)
            and complete["behavior_end"] == family["completion"]
            and complete["ego_cleared_conflict"] is True,
            "fixture completion lacks confirmed behavior end and Ego clearance",
        )
    matching = [
        event
        for event in official["events"]
        if event["event_type"] == family["event"]
        and event["criterion"] == "CollisionTest"
        and event["actor_id"] == actor
        and event["criterion_subject_id"] == ego
        and event["official_entry_group_size"] == 1
        and (
            source_clock(exposed) == event["occurred"]
            or strictly_before(exposed, event["occurred"])
        )
        and (
            ended is None
            or strictly_before(event["occurred"], ended)
            or event["occurred"] == source_clock(ended)
        )
    ]
    if matching:
        report["outcome"] = "failure"
        report["resolved"] = stage(True, source=matching[0]["source"])
        report["failed"] = stage(True, source=matching[0]["source"])
    elif ended and not any(
        group["type"] == family["event"] for group in official["unpaired"]
    ):
        report["outcome"] = "success"
        report["resolved"] = stage(True, source=ended)
        report["failed"] = stage(False, source=ended)
    else:
        report["outcome"] = "unresolved"


def build_review(project, attempt, route_xml=None, *, cpu_facts=None):
    if cpu_facts is not None:
        require(
            attempt.source_kind == CPU_SOURCE
            and cpu_facts.get("input_manifest_sha256") == attempt.sha256
            and all(cpu_facts.get(k) == v for k, v in attempt.identity.items()),
            "fixture facts rejected for a different source, Run, Attempt or Seal",
        )
    facts = {} if cpu_facts is None else cpu_facts["scenarios"]
    if route_xml is None:
        require(
            attempt.source_kind == NATIVE_SOURCE
            and attempt.manifest["telemetry"]["state"] != "complete"
            and EXPOSURES not in attempt.manifest["files"],
            "verified Route XML required for observed exposure",
        )
    plans = planned_scenarios(project, attempt, route_xml) if route_xml else {}
    observed, groups = scoped_rows(attempt, plans)
    official = original_official(attempt)
    selected = {name: plan for name, plan in plans.items() if plan["type"] in FAMILIES}
    require(facts.keys() <= selected.keys(), "fixture references an unknown scenario")
    actors = [item["actor_id"] for item in facts.values()]
    require(
        all(integer(actor) for actor in actors) and len(set(actors)) == len(actors),
        "fixture Actor attributed to multiple scenario instances",
    )
    scenarios = []
    for name, plan in selected.items():
        review = native_scenario(attempt, plan, groups[name])
        if name in facts:
            apply_cpu_facts(review, facts[name], observed, groups[name], official)
        exposed = review["ego_exposed"]
        activated = review["activated"]
        bound = (
            exposed["source"]
            if exposed["value"] is True
            else activated["source"]
            if activated["value"] is True
            else None
        )
        review["official_events_before_exposure_or_activation"] = [
            {
                "event_id": event["event_id"],
                "relative_to": "verified_exposure"
                if exposed["value"] is True
                else "first_observed_activation",
            }
            for event in official["events"]
            if bound is not None and strictly_before(event["occurred"], bound)
        ]
        scenarios.append(review)
    attempt.recheck_sources(
        ("run.json", OBSERVATIONS, EXPOSURES, OFFICIAL, EVENTS, "outcome.json")
    )
    return {
        "schema": SCHEMA,
        **attempt.identity,
        "source_kind": attempt.source_kind,
        "input_manifest_sha256": attempt.sha256,
        "data_role": "evaluation_only",
        "final_statistics_eligible": False,
        "expert_eligible": False,
        "observation_state": "observed" if observed else "not_observed",
        "observation_reason": None
        if observed
        else "sealed_world_observations_unavailable",
        "level_c_denominator": None,
        "level_c_denominator_reason": (
            "no_observations"
            if not observed
            else "cpu_contract_fixture"
            if attempt.source_kind == CPU_SOURCE
            else "native_interaction_evidence_not_available"
        ),
        "official_route": official,
        "scenarios": scenarios,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--route-xml", type=Path)
    parser.add_argument("--allow-fixture", action="store_true")
    args = parser.parse_args()
    try:
        attempt = SealedAttempt.open(
            args.project,
            args.bundle,
            args.manifest_sha256,
            allow_fixture=args.allow_fixture,
        )
        result = build_review(args.project, attempt, args.route_xml)
        print(diagnostic_bytes(result).decode(), end="")
    except (ValueError, OSError, KeyError, ElementTree.ParseError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
