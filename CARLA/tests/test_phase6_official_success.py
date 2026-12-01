"""The frozen Dev10 success predicate and gate, using explicit CPU inputs only."""

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_phase6_eval import official
from test_phase6_export import BATCH, export, runner
from test_phase6_stop_provenance import PROJECT as RUNS
from phase6_diagnostic_inputs import NATIVE_SOURCE, SealedAttempt
from phase6_official_success import (
    FROZEN_CATALOG_SHA256,
    PURPOSE,
    REGISTRATION_SCHEMA,
    REQUIRED_INFRACTIONS,
    dev10_success,
    frozen_catalog,
    registration_status,
    route_success,
)
from phase6_records import Identity
from phase6_trigger_metrics import evaluate_batch


RUN_STARTED = "2026-01-01T00:00:00+00:00"


def record(status, **infractions):
    items = dict.fromkeys(REQUIRED_INFRACTIONS, []) | infractions
    return {
        "status": status,
        "infractions": items,
        "num_infractions": sum(len(item) for item in items.values()),
    }


def plan_for(catalog):
    routes = catalog["sets"]["dev10"]
    return {
        "schema": catalog["schema"],
        "run_id": BATCH,
        "data_role": "evaluation_only",
        "protocol": catalog["protocol"],
        "model": catalog["model"],
        "set": "dev10",
        "manifest_sha256": FROZEN_CATALOG_SHA256,
        "baseline_sha256": "b" * 64,
        "probe_sha256": "c" * 64,
        "routes": routes,
        "route_ids": [row["route"] for row in routes],
        "started_at": RUN_STARTED,
    }


def sample_inputs(plan):
    """In-memory gate facts. No native Attempt is built from these facts."""
    statuses = [
        record("Completed", red_light=["crossed red"]),
        record("Completed", min_speed_infractions=["minimum speed"]),
        record("Perfect"),
        record("Failed - Agent got blocked", vehicle_blocked=["blocked"]),
        *(record("Perfect") for _ in range(6)),
    ]
    entries = []
    for i, (route, verdict) in enumerate(zip(plan["route_ids"], statuses), 1):
        identity = Identity.for_attempt(BATCH, route, f"000001-{i:032x}")
        entries.append(
            {
                **asdict(identity),
                "input_manifest_sha256": f"{i:064x}",
                "attempt_state": "completed"
                if verdict["status"] in runner.COMPLETED
                else "driving_failed",
                "disposition": "OFFICIAL_RESULT",
                "official_route_result_eligible": True,
                "attempt_started_at": f"2026-01-01T00:{i:02d}:00+00:00",
                "bench2drive_route_success": route_success(verdict),
            }
        )
    return entries


class OfficialSuccessTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(RUNS, RUNS.resolve())
        area = TemporaryDirectory(dir=RUNS)
        self.addCleanup(area.cleanup)
        self.project = Path(area.name)
        self.catalog = frozen_catalog()
        self.assertIsNotNone(self.catalog)
        self.plan = plan_for(self.catalog)

    def gate(self, entries, *, plan=None, registration=None, source=NATIVE_SOURCE):
        # The positive calculation here is a pure function test over synthetic facts.
        return dev10_success(
            plan or self.plan,
            entries,
            source_kind=source,
            catalog=self.catalog,
            registration=registration or {"state": "VERIFIED", "reason": None},
        )

    def registration(self, run_sha, name="registration.json", **fields):
        raw = json.dumps(
            {
                "schema": REGISTRATION_SCHEMA,
                "data_role": "evaluation_only",
                "source_kind": "approved_official_dev10_registration",
                "evaluation_purpose": PURPOSE,
                "decision_id": "cpu-contract-test-only",
                "approved_at": "2025-12-31T23:59:59+00:00",
                "evaluation_batch_id": self.plan["run_id"],
                "input_run_sha256": run_sha,
                "route_catalog_sha256": FROZEN_CATALOG_SHA256,
                "official_dev10_xml_sha256": self.catalog["benchmark_source"]["sha256"],
                "route_ids": self.plan["route_ids"],
                **fields,
            }
        ).encode()
        path = self.project / name
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()

    def test_route_predicate_counts_only_min_speed_exception_and_accepts_perfect(self):
        cases = (
            (record("Completed", collisions_vehicle=["collision"]), False),
            (record("Completed", min_speed_infractions=["min speed"]), True),
            (record("Perfect"), True),
            (record("Failed - Agent got blocked", vehicle_blocked=["blocked"]), False),
            (record("Completed", route_timeout=["timed out"]), False),
            (
                record(
                    "Completed", min_speed_infractions=["min speed"], red_light=["red"]
                ),
                False,
            ),
        )
        for case, expected in cases:
            with self.subTest(case=case["status"], violations=case["num_infractions"]):
                self.assertIs(route_success(case)["value"], expected)

    def test_missing_or_malformed_official_inventory_leaves_route_unverified(self):
        complete = record("Completed")
        cases = (
            (None, "official_checkpoint_unavailable"),
            (
                {"status": "Completed", "infractions": {}},
                "official_infraction_inventory_incomplete",
            ),
            (
                {
                    **complete,
                    "infractions": {**complete["infractions"], "red_light": 0},
                },
                "official_infraction_inventory_malformed",
            ),
            (
                {**complete, "num_infractions": 1},
                "official_infraction_total_disagrees_with_lists",
            ),
        )
        for evidence, reason in cases:
            with self.subTest(reason=reason):
                result = route_success(evidence)
                self.assertEqual(result["state"], "UNVERIFIED")
                self.assertIsNone(result["value"])
                self.assertEqual(result["reason"], reason)

    def test_complete_first_dev10_gate_uses_ten_and_excludes_later_success(self):
        entries = sample_inputs(self.plan)
        later = {
            **entries[0],
            "attempt_id": "000002-" + "f" * 32,
            "attempt_started_at": "2026-01-01T01:00:00Z",
            "bench2drive_route_success": route_success(record("Perfect")),
        }
        rate, gate = self.gate([*entries, later])
        self.assertEqual(
            (rate["numerator"], rate["denominator"], rate["value"]), (8, 10, 0.8)
        )
        self.assertTrue(gate["first_attempt_order_verified"])
        self.assertEqual(len(gate["first_attempt_evidence"]), 10)
        self.assertEqual(
            gate["excluded_later_or_invalid_attempts"][0]["attempt_id"],
            later["attempt_id"],
        )

    def test_missing_first_repeat_ordinal_and_error_cannot_use_later_result(self):
        entries = sample_inputs(self.plan)
        later = {
            **entries[0],
            "attempt_id": "000002-" + "f" * 32,
            "attempt_started_at": "2026-01-01T01:00:00Z",
        }
        ambiguous = {**entries[0], "attempt_id": "000001-" + "f" * 32}
        error = {
            **entries[0],
            "attempt_state": "infrastructure_error",
            "disposition": "EXECUTION_ERROR",
            "official_route_result_eligible": False,
            "bench2drive_route_success": route_success(None),
        }
        for records, reason in (
            ([later, *entries[1:]], "missing_first_physical_attempt"),
            ([ambiguous, *entries], "multiple_first_physical_attempts"),
            (
                [error, later, *entries[1:]],
                "first_attempt_has_no_official_evaluator_result",
            ),
        ):
            with self.subTest(reason=reason):
                rate, gate = self.gate(records)
                self.assertEqual(gate["first_attempt_evidence"][0]["reason"], reason)
                self.assertIsNone(rate["denominator"])
                self.assertIsNone(rate["value"])

    def test_partial_run_or_unverified_purpose_has_no_formal_denominator(self):
        entries = sample_inputs(self.plan)
        incomplete = {
            **self.plan,
            "routes": self.plan["routes"][:-1],
            "route_ids": self.plan["route_ids"][:-1],
        }
        for kwargs, blocker in (
            ({"plan": incomplete}, "run_is_not_full_frozen_dev10"),
            (
                {
                    "registration": {
                        "state": "NOT_SUPPLIED",
                        "reason": "registration_missing",
                    }
                },
                "registration_missing",
            ),
            ({"source": "cpu_contract_fixture"}, "source_not_native_carla_evaluation"),
        ):
            with self.subTest(blocker=blocker):
                rate, gate = self.gate(entries, **kwargs)
                self.assertIn(blocker, gate["blockers"])
                self.assertIsNone(rate["denominator"])
                self.assertIsNone(rate["value"])

    def test_original_route_order_and_earlier_claimed_retry_guard(self):
        entries = sample_inputs(self.plan)
        swapped_clock = {**entries[1], "attempt_started_at": "2026-01-01T00:00:01Z"}
        rate, gate = self.gate([entries[0], swapped_clock, *entries[2:]])
        self.assertIn("original_dev10_attempt_order_unverified", gate["blockers"])
        self.assertIsNone(rate["value"])
        earlier_repeat = {
            **entries[0],
            "attempt_id": "000002-" + "f" * 32,
            "attempt_started_at": "2026-01-01T00:00:01Z",
        }
        rate, gate = self.gate([*entries, earlier_repeat])
        self.assertEqual(
            gate["first_attempt_evidence"][0]["reason"],
            "later_attempt_clock_conflicts_with_original_attempt",
        )
        self.assertIsNone(rate["value"])

    def test_registration_verifies_purpose_run_binding_sha_and_time(self):
        sha = "a" * 64
        authorized = self.registration(sha)

        def check(spec):
            return registration_status(
                self.project,
                spec,
                inputs=(),
                plan=self.plan,
                run_sha=sha,
                catalog=self.catalog,
            )

        self.assertEqual(check(authorized)["state"], "VERIFIED")
        cases = (
            ((authorized[0], "b" * 64), "official_dev10_registration_sha256_mismatch"),
            (
                self.registration(sha, "smoke.json", evaluation_purpose="pilot_smoke"),
                "official_dev10_evaluation_purpose_unverified",
            ),
            (
                self.registration("b" * 64, "wrong-run.json"),
                "registration_does_not_bind_frozen_dev10_run",
            ),
            (
                self.registration(sha, "late.json", approved_at=RUN_STARTED),
                "official_dev10_approval_not_verified_before_run_start",
            ),
        )
        for spec, reason in cases:
            self.assertEqual(check(spec)["reason"], reason)

    def test_full_verified_cpu_seals_stay_outside_official_dev10_metric(self):
        plan = {
            **self.plan,
            "source_kind": "cpu_contract_fixture",
            "fixture_provenance": "synthetic Dev10 completeness and success cases",
        }
        run = self.project / "cpu" / BATCH
        run.mkdir(parents=True)
        runner.write_json(run / "run.json", plan)
        inputs = []
        for i, route in enumerate(plan["route_ids"], 1):
            identity = Identity.for_attempt(BATCH, route, f"000001-{i:032x}")
            attempt = run / "attempts" / str(route) / identity.attempt_id
            attempt.mkdir(parents=True)
            runner.write_json(
                attempt / "attempt.json",
                {
                    **asdict(identity),
                    "run_id": BATCH,
                    "route": route,
                    "started_at": f"2026-01-01T00:{i:02d}:00Z",
                },
            )
            checkpoint = official(attempt, route, status="Completed")
            snapshot = runner.read_json(checkpoint)
            snapshot["_checkpoint"]["records"][0].update(
                record("Completed", red_light=["traffic violation"])
                if i == 1
                else record("Completed", min_speed_infractions=["min speed"])
            )
            runner.write_json(checkpoint, snapshot)
            runner.write_json(
                attempt / "outcome.json", runner.outcome(attempt, route, 0)
            )
            seal = export.export_attempt(
                self.project, run, attempt, self.project / "exports", fixture=True
            )
            inputs.append((seal["path"], seal["manifest_sha256"]))
        sha = runner.sha256(run / "run.json")
        report = evaluate_batch(
            self.project,
            inputs,
            allow_fixture=True,
            dev10_registration_spec=self.registration(sha),
        )
        self.assertEqual(report["schema"], "phase6-trigger-validation/v2")
        self.assertNotIn("official_success", report["summary"])
        self.assertEqual(
            report["summary"]["official_attempt_completion_rate"]["value"], 1.0
        )
        self.assertFalse(report["attempts"][0]["bench2drive_route_success"]["value"])
        self.assertTrue(report["attempts"][1]["bench2drive_route_success"]["value"])
        self.assertEqual(
            report["official_dev10_gate"]["registration"]["state"], "VERIFIED"
        )
        self.assertIn(
            "source_not_native_carla_evaluation",
            report["official_dev10_gate"]["blockers"],
        )
        self.assertIsNone(
            report["summary"]["official_dev10_success_rate"]["denominator"]
        )
        self.assertIsNone(report["summary"]["official_dev10_success_rate"]["value"])
        path, supplied_sha = inputs[0]
        self.assertEqual(
            SealedAttempt.open(
                self.project, Path(path), supplied_sha, allow_fixture=True
            ).source_kind,
            "cpu_contract_fixture",
        )
