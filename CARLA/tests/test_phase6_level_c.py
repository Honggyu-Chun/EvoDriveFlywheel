"""CPU fixtures distinguish ScenarioRunner activation from verified interaction."""

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_phase6_diagnostic_inputs import ROOT
from test_phase6_export import build_fixture, export, runner
from test_phase6_stop_provenance import fixture_context
from phase6_diagnostic_inputs import SealedAttempt
from phase6_level_c import (
    ACTIVATION_SOURCE,
    FAMILIES,
    apply_cpu_facts,
    build_review,
    native_scenario,
    planned_scenarios,
    scoped_rows,
)
from phase6_records import Clock, Identity, JsonlBundle, Recorder


PILOT = {3255: "ParkingCrossingPedestrian", 26405: "StaticCutIn"}
ASSET_ROOT = next(
    (
        parent
        for parent in ROOT.parents
        if (parent / "TFv6/lead" / runner.ROUTES).is_dir()
    ),
    None,
)
SET_A = ROOT / "phase6-w3-pilot/set-a-smoke-observation/data-handoff.json"


def clock(frame):
    elapsed = (frame - 200) * 50_000
    return Clock(frame, 10_000_000 + elapsed, elapsed, 20_000_000 + elapsed * 1_000)


def level_c_fixture(project, route, *, activity="active", event=None, index=3520):
    family = PILOT[route]
    scenario_id = "scenario:1"
    run, attempt = build_fixture(project, mode="baseline", route=route, index=index)
    plan = runner.read_json(run / "run.json")
    catalog = runner.read_json(runner.MANIFEST)["sets"]["dev10"]
    plan.update(set="dev10", routes=[row for row in catalog if row["route"] == route])
    plan["phase6_observer"] = {
        "schema": "phase6/v0.1",
        "hooks_sha256": "a" * 64,
        "records_sha256": "d" * 64,
    }
    runner.write_json(run / "run.json", plan)
    if event:
        label, _, criterion, other, occurred = event
        (checkpoint,) = attempt.glob("*/evaluation/checkpoint_endpoint.json")
        report = runner.read_json(checkpoint)
        official = report["_checkpoint"]["records"][0]
        official["infractions"][label] = ["CPU-only exact official event"]
        if criterion == "AgentBlockedTest":
            official["status"] = "Failed - Agent got blocked"
        runner.write_json(checkpoint, report)
        runner.write_json(attempt / "outcome.json", runner.outcome(attempt, route, 0))
    identity = Identity.for_attempt(plan["run_id"], route, attempt.name)
    journal = JsonlBundle(attempt / "phase6", identity, "cpu_contract_fixture")
    recorder = Recorder(
        identity,
        journal,
        planned=[{"scenario_id": scenario_id, "name": f"{family}_1", "type": family}],
    )
    for frame in range(200, 207):
        stamp = clock(frame)
        pose, lane = fixture_context(stamp)
        recorder.observe(
            stamp, {"rgb_2": (frame, stamp.simulation_time_us)}, pose=pose, lane=lane
        )
        prediction = recorder.predict(stamp, {"frame": "tfv6_plan_ego"})
        control = recorder.generate_control(
            stamp, {"brake": 0.0}, {"prediction_id": prediction}
        )
        recorder.apply_control(stamp, control, {"brake": 0.0})
        if activity != "planned":
            activated = activity == "active" and frame >= 202
            declared_unexposed = activity == "finished_unexposed" and frame == 206
            recorder.exposure(
                stamp,
                scenario_id,
                active=activated,
                exposed=False if declared_unexposed else None,
                valid=None,
                outcome="unexposed" if declared_unexposed else "unresolved",
                evidence={
                    "activation_source": ACTIVATION_SOURCE,
                    "actor_ids_alive": [42, 84],
                    "scenario_runner_status": "RUNNING",
                    "cpu_frame_marker": frame,
                },
            )
        if event and frame == 206:
            recorder.official_event(
                stamp,
                "cpu-event",
                event_type=event[1],
                criterion=criterion,
                occurred_frame=occurred,
                actor_id=other,
                criterion_subject_id=1,
                payload={"message": "CPU-only exact official event"},
            )
    journal.finish(True)
    return export.export_attempt(
        project, run, attempt, project / "export", fixture=True
    )


def cpu_facts(attempt, *, outcome=None, actor=42):
    family = FAMILIES[PILOT[attempt.identity["route_id"]]]
    facts = {
        "actor_id": actor,
        "ego_actor_id": 1,
        "role": family["role"],
        "start": {
            **asdict(clock(202)),
            "behavior": family["behavior"],
            "ego_trigger": "InTriggerDistanceToLocation",
        },
        "movement": [
            {
                **asdict(clock(frame)),
                "frame": "carla_world",
                "teleported": False,
                "xyz_m": xyz,
            }
            for frame, xyz in ((202, [100, 15, 3]), (203, [100.5, 14.75, 3]))
        ],
    }
    if outcome is not None:
        facts["exposure"] = {
            **asdict(clock(204)),
            "ego_and_actor_in_same_conflict": True,
            "valid": outcome != "invalid",
            "invalid_reason": "cpu_simulated_setup_invalid",
        }
    if outcome == "success":
        facts["completion"] = {
            **asdict(clock(206)),
            "behavior_end": family["completion"],
            "ego_cleared_conflict": True,
        }
    return {
        **attempt.identity,
        "input_manifest_sha256": attempt.sha256,
        "scenarios": {"scenario:1": facts},
    }


@unittest.skipIf(ASSET_ROOT is None, "pinned LEAD route XML is absent")
class LevelCReviewTests(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory(dir=ROOT)
        self.addCleanup(area.cleanup)
        self.project = Path(area.name)

    def source(self, route=3255, **kwargs):
        receipt = level_c_fixture(self.project, route, **kwargs)
        return SealedAttempt.open(
            self.project,
            Path(receipt["path"]),
            receipt["manifest_sha256"],
            allow_fixture=True,
        )

    def report(self, attempt, **options):
        xml = (
            ASSET_ROOT
            / "TFv6/lead"
            / runner.ROUTES
            / f"{attempt.identity['route_id']}.xml"
        )
        return build_review(ASSET_ROOT, attempt, xml, **options)

    def test_planned_only_alive_inactive_and_active_without_movement(self):
        for index, activity in enumerate(("planned", "spawned", "active"), 3520):
            with self.subTest(activity=activity):
                result = self.report(self.source(activity=activity, index=index))
                (scenario,) = result["scenarios"]
                self.assertTrue(scenario["planned"]["value"])
                self.assertEqual(
                    scenario["plan"]["route_var_expected_if_instantiated"],
                    "ScenarioRouteNumber0",
                )
                self.assertIs(
                    scenario["spawned"]["value"],
                    None if activity == "planned" else True,
                )
                self.assertIs(
                    scenario["activated"]["value"],
                    True if activity == "active" else None,
                )
                if activity == "spawned":
                    self.assertIs(
                        scenario["last_producer_sample"]["actual_active"], False
                    )
                    self.assertEqual(
                        [
                            source["actor_id"]
                            for source in scenario["spawned"]["source"]
                        ],
                        [42, 84],
                    )
                for name in (
                    "behavior_started",
                    "actor_moved",
                    "interaction_relevant",
                    "ego_exposed",
                    "valid",
                    "resolved",
                    "failed",
                ):
                    self.assertIsNone(scenario[name]["value"])
                self.assertEqual(scenario["outcome"], "unconfirmed")
                self.assertIsNone(result["level_c_denominator"])

    def test_confirmed_motion_and_relevance_leave_actual_exposure_open(self):
        attempt = self.source()
        (scenario,) = self.report(attempt, cpu_facts=cpu_facts(attempt))["scenarios"]
        self.assertTrue(scenario["behavior_started"]["value"])
        self.assertTrue(scenario["actor_moved"]["value"])
        self.assertTrue(scenario["interaction_relevant"]["value"])
        self.assertEqual(scenario["actor_id"], 42)
        self.assertEqual(
            scenario["actor_moved"]["source"]["to"]["xyz_m"], [100.5, 14.75, 3]
        )
        self.assertIsNone(scenario["ego_exposed"]["value"])

    def test_observed_final_unexposed_preserves_explicit_negative(self):
        attempt = self.source(activity="finished_unexposed")
        report = self.report(attempt)
        (scenario,) = report["scenarios"]
        self.assertEqual(report["observation_state"], "observed")
        self.assertIs(scenario["activated"]["value"], False)
        self.assertIs(scenario["ego_exposed"]["value"], False)
        self.assertEqual(scenario["outcome"], "unexposed")
        self.assertIsNone(scenario["valid"]["value"])
        self.assertIsNone(report["level_c_denominator"])

    def test_valid_success_requires_explicit_clearance_and_failure_needs_same_actor(
        self,
    ):
        for index, (route, infraction, event_type) in enumerate(
            (
                (3255, "collisions_pedestrian", "COLLISION_PEDESTRIAN"),
                (26405, "collisions_vehicle", "COLLISION_VEHICLE"),
            ),
            3530,
        ):
            with self.subTest(route=route):
                success = self.source(route, index=index)
                valid = self.report(
                    success, cpu_facts=cpu_facts(success, outcome="success")
                )
                (resolved,) = valid["scenarios"]
                self.assertTrue(resolved["valid"]["value"])
                self.assertEqual(resolved["outcome"], "success")
                self.assertTrue(resolved["resolved"]["value"])
                self.assertIs(resolved["failed"]["value"], False)
                unresolved = self.report(
                    success, cpu_facts=cpu_facts(success, outcome="open")
                )["scenarios"][0]
                self.assertEqual(unresolved["outcome"], "unresolved")
                failure = self.source(
                    route,
                    index=index + 10,
                    event=(infraction, event_type, "CollisionTest", 42, 205),
                )
                report = self.report(
                    failure, cpu_facts=cpu_facts(failure, outcome="failure")
                )
                (failed,) = report["scenarios"]
                event = report["official_route"]["events"][0]
                self.assertEqual(
                    (failed["outcome"], failed["failed"]["value"]), ("failure", True)
                )
                self.assertEqual(event["source"], failed["failed"]["source"])
                self.assertEqual(
                    (
                        event["occurred"]["world_frame"],
                        event["first_seen"]["world_frame"],
                    ),
                    (205, 206),
                )
                self.assertIsNone(report["level_c_denominator"])

    def test_pre_exposure_official_driving_failure_is_kept_at_route_scope(self):
        blocked = self.source(
            event=("vehicle_blocked", "VEHICLE_BLOCKED", "AgentBlockedTest", None, 201)
        )
        report = self.report(blocked)
        (scenario,) = report["scenarios"]
        official = report["official_route"]
        self.assertEqual(
            (official["state"], official["status"]),
            ("driving_failed", "Failed - Agent got blocked"),
        )
        self.assertEqual(
            scenario["official_events_before_exposure_or_activation"],
            [
                {
                    "event_id": official["events"][0]["event_id"],
                    "relative_to": "first_observed_activation",
                }
            ],
        )
        self.assertIsNone(scenario["failed"]["value"])
        self.assertIsNone(scenario["ego_exposed"]["value"])
        self.assertIsNone(report["level_c_denominator"])
        before_activation = self.source(
            activity="spawned",
            index=3521,
            event=("vehicle_blocked", "VEHICLE_BLOCKED", "AgentBlockedTest", None, 201),
        )
        early = self.report(before_activation)
        self.assertEqual(
            early["official_route"]["events"][0]["occurred"]["world_frame"], 201
        )
        self.assertEqual(early["official_route"]["state"], "driving_failed")
        self.assertIsNone(early["scenarios"][0]["activated"]["value"])
        self.assertIsNone(early["scenarios"][0]["failed"]["value"])

    def test_invalid_exposure_and_wrong_actor_clock_run_or_seal(self):
        attempt = self.source()
        fixture = cpu_facts(attempt, outcome="invalid")
        invalid = self.report(attempt, cpu_facts=fixture)["scenarios"][0]
        self.assertTrue(invalid["ego_exposed"]["value"])
        self.assertIs(invalid["valid"]["value"], False)
        self.assertEqual(invalid["outcome"], "invalid")
        for field, value, reason in (
            ("actor_id", 99, "Actor not alive"),
            ("ego_actor_id", 2, "Ego Actor does not match"),
            ("role", "cut_in_vehicle", "role mismatch"),
            ("evaluation_run_id", "a" * 32, "Run, Attempt or Seal"),
            ("input_manifest_sha256", "b" * 64, "Run, Attempt or Seal"),
        ):
            with self.subTest(field=field):
                altered = deepcopy(fixture)
                owner = (
                    altered["scenarios"]["scenario:1"]
                    if field in ("actor_id", "ego_actor_id", "role")
                    else altered
                )
                owner[field] = value
                with self.assertRaisesRegex(ValueError, reason):
                    self.report(attempt, cpu_facts=altered)
        altered = deepcopy(fixture)
        altered["scenarios"]["scenario:1"]["movement"][1]["simulation_time_us"] += 1
        with self.assertRaisesRegex(ValueError, "World clock mismatch"):
            self.report(attempt, cpu_facts=altered)
        wrong_xml = ASSET_ROOT / "TFv6/lead" / runner.ROUTES / "26405.xml"
        with self.assertRaisesRegex(ValueError, "Route XML differs"):
            build_review(ASSET_ROOT, attempt, wrong_xml)

    def test_repeated_scenario_family_keeps_different_actor_outcomes(self):
        attempt = self.source(
            event=(
                "collisions_pedestrian",
                "COLLISION_PEDESTRIAN",
                "CollisionTest",
                42,
                205,
            )
        )
        official = self.report(attempt)["official_route"]
        xml = ASSET_ROOT / "TFv6/lead" / runner.ROUTES / "3255.xml"
        (plan,) = planned_scenarios(ASSET_ROOT, attempt, xml).values()
        observed, samples = scoped_rows(attempt, {"scenario:1": plan})
        outcomes = {}
        for index, actor in ((1, 42), (2, 84)):
            identifier = f"scenario:{index}"
            scope = {
                frame: {
                    **row,
                    "scenario_id": identifier,
                    "evidence": {**row["evidence"], "actor_ids_alive": [actor]},
                }
                for frame, row in samples["scenario:1"].items()
            }
            fact = cpu_facts(attempt, outcome="failure", actor=actor)["scenarios"][
                "scenario:1"
            ]
            review = native_scenario(
                attempt, {**plan, "scenario_id": identifier}, scope
            )
            apply_cpu_facts(review, fact, observed, scope, official)
            outcomes[identifier] = (review["actor_id"], review["outcome"])
        self.assertEqual(
            outcomes, {"scenario:1": (42, "failure"), "scenario:2": (84, "unresolved")}
        )

    @unittest.skipUnless(SET_A.is_file(), "local Set A evidence is absent")
    def test_native_set_a_errors_are_unobserved_not_zero_denominators(self):
        for case in runner.read_json(SET_A)["routes"]:
            with self.subTest(route=case["route"]):
                entry = case["export"]
                attempt = SealedAttempt.open(
                    ASSET_ROOT, Path(entry["path"]), entry["manifest"]["sha256"]
                )
                result = build_review(ASSET_ROOT, attempt)
                self.assertEqual(result["observation_state"], "not_observed")
                self.assertIsNone(result["level_c_denominator"])
                self.assertEqual(
                    result["official_route"]["state"], "infrastructure_error"
                )
                self.assertEqual(result["scenarios"], [])
                with self.assertRaisesRegex(ValueError, "fixture facts rejected"):
                    build_review(
                        ASSET_ROOT,
                        attempt,
                        cpu_facts={"input_manifest_sha256": attempt.sha256},
                    )
