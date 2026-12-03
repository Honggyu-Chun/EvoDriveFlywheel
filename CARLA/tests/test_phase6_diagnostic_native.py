"""Check source separation and native record matching without a CARLA success seal."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from test_phase6_diagnostic_inputs import EVENT_ID, ROOT, diagnostic_fixture
from test_phase6_stop_provenance import fixture_context
from phase6_diagnose import diagnose
from phase6_diagnostic_inputs import (
    CONTROLS,
    CPU_RULES,
    NATIVE_RULES,
    SealedAttempt,
    publish_trace,
    verify_report,
)
from phase6_diagnostic_native import SNAPSHOT_SOURCE, actor_measurements, actor_snapshot
from phase6_export import inspect
from phase6_records import Clock


CLI = Path(__file__).resolve().parents[1] / "tools" / "phase6_diagnose.py"


def native_record():
    """Synthetic journal rows for unit testing alignment only."""
    stamp = Clock(102, 5_100_000, 100_000, 502)
    pose, lane = fixture_context(stamp)
    when = {
        "world_frame": stamp.world_frame,
        "simulation_time_us": stamp.simulation_time_us,
        "route_time_us": stamp.route_time_us,
    }
    observation = {**when, "observation_id": "obs:102", "ego_pose": pose, "lane": lane}
    actor = {
        "actor_id": 42,
        "type_id": "vehicle.synthetic",
        "origin_world_m": [3.0, 4.0, 0.1],
        "velocity_world_mps": [3.0, 4.0, 0.0],
        "distance_m": 6.0,
    }
    context = {
        "state": "observed",
        "source": SNAPSHOT_SOURCE,
        "coordinate_frame": "carla_world",
        "ego_actor_id": 1,
        "lane": lane,
        "actors": [actor],
        "radius_m": 40.0,
        "scan_truncated": False,
        "selection_truncated": True,
    }
    clip = {
        "clip_id": "synthetic-clip",
        "frames": [
            {**when, "capture": {"observation_id": "obs:102", "world_context": context}}
        ],
    }
    return observation, clip


class NativeDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(ROOT, ROOT.resolve())
        directory = TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name)

    def fixture(self, name="input", **options):
        root = self.project / name
        root.mkdir()
        receipt = diagnostic_fixture(root, **options)
        return SealedAttempt.open(
            self.project,
            Path(receipt["path"]),
            receipt["manifest_sha256"],
            allow_fixture=True,
        )

    def cli(self, attempt, *args):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(CLI),
                "--project",
                str(self.project),
                "--bundle",
                str(attempt.path),
                "--manifest-sha256",
                attempt.sha256,
                "--event-id",
                EVENT_ID,
                "--world-frame",
                "102",
                *map(str, args),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_native_default_rejects_cpu_and_cpu_case_option_before_opening(self):
        attempt = self.fixture()
        target = self.project / "diagnostics"
        result = self.cli(attempt, "--output-dir", target)
        self.assertEqual(result.returncode, 2)
        self.assertIn("explicitly allow CPU contract fixtures", result.stderr)
        bogus = self.cli(
            attempt,
            "--output-dir",
            target,
            "--cpu-case",
            self.project / "absent.json",
            "--cpu-case-sha256",
            "a" * 64,
        )
        self.assertEqual(bogus.returncode, 2)
        self.assertIn("--cpu-case is only available with --allow-fixture", bogus.stderr)
        self.assertFalse(target.exists())

    def test_cpu_label_cannot_be_promoted_even_with_rehashed_manifest(self):
        attempt = self.fixture()
        path = attempt.path / "manifest.json"
        altered = {**attempt.manifest, "source_kind": "carla_evaluation"}
        data = json.dumps(altered).encode()
        path.write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        with self.assertRaisesRegex(
            ValueError, "CPU fixture provenance cannot be promoted"
        ):
            SealedAttempt.open(self.project, attempt.path, sha)

    def test_verified_cpu_output_keeps_schema_and_rejects_relabelled_output(self):
        attempt = self.fixture()
        report = diagnose(attempt, EVENT_ID, 102)
        self.assertEqual(report["schema"], CPU_RULES)
        self.assertNotIn("derivation", report)
        target = self.project / "diagnostics"
        for fake in (
            {**report, "schema": NATIVE_RULES, "source_kind": "carla_evaluation"},
            {**report, "schema": NATIVE_RULES},
        ):
            with self.assertRaises(ValueError):
                publish_trace(self.project, attempt, target, fake)
        self.assertFalse(target.exists())
        result = self.cli(attempt, "--output-dir", target, "--allow-fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        path = Path(result.stdout.strip())
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        receipt = self.cli(
            attempt, "--verify-report", path, "--report-sha256", sha, "--allow-fixture"
        )
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        self.assertEqual(
            json.loads(receipt.stdout)["source_kind"], "cpu_contract_fixture"
        )
        self.assertEqual(json.loads(receipt.stdout)["event_id"], EVENT_ID)

    def test_report_verifier_rejects_changed_bytes_event_world_frame_and_seal(self):
        attempt = self.fixture()
        report = diagnose(attempt, EVENT_ID, 102)
        path = publish_trace(
            self.project, attempt, self.project / "diagnostics", report
        )
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        verify_report(self.project, attempt, path, sha, report)
        with self.assertRaisesRegex(ValueError, "diagnosis SHA-256 mismatch"):
            verify_report(self.project, attempt, path, "a" * 64, report)
        with self.assertRaisesRegex(ValueError, "this seal, Event or World Frame"):
            verify_report(
                self.project, attempt, path, sha, diagnose(attempt, EVENT_ID, 103)
            )
        with self.assertRaisesRegex(ValueError, "Event ID absent"):
            diagnose(attempt, "off:unrecorded", 102)
        another = self.fixture(
            name="different", rule_inputs={"command": {"steer": 0.5}}
        )
        self.assertEqual(attempt.identity, another.identity)
        self.assertNotEqual(attempt.sha256, another.sha256)
        with self.assertRaisesRegex(ValueError, "this seal, Event or World Frame"):
            verify_report(
                self.project, another, path, sha, diagnose(another, EVENT_ID, 102)
            )
        forged = self.project / "forged.json"
        data = json.dumps(
            {**report, "root_cause_candidates": ["CONTROL_SUSPECTED"]}
        ).encode()
        forged.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "differs from the rule result"):
            verify_report(
                self.project, attempt, forged, hashlib.sha256(data).hexdigest(), report
            )
        self.assertEqual(
            inspect(attempt.path, attempt.sha256, allow_fixture=True)[0],
            attempt.manifest,
        )

    def test_recheck_rejects_a_same_size_source_changed_after_admission(self):
        attempt = self.fixture()
        attempt.recheck_sources((CONTROLS,))
        path = attempt.path / CONTROLS
        raw = path.read_bytes()
        changed = raw.replace(b'"brake":0.0', b'"brake":0.1', 1)
        self.assertNotEqual(raw, changed)
        self.assertEqual(len(raw), len(changed))
        path.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, "sealed diagnostic source changed"):
            attempt.recheck_sources((CONTROLS,))

    def test_actor_record_bound_to_exact_snapshot_without_proving_visibility(self):
        observation, clip = native_record()
        result = actor_snapshot([clip], observation, 1, 42)
        self.assertEqual(result["state"], "OBSERVED")
        self.assertEqual(result["source"]["world_frame"], 102)
        self.assertEqual(result["source"]["actor_id"], 42)
        self.assertTrue(result["sample"]["coverage"]["selection_truncated"])
        self.assertNotIn("visible", result["sample"])
        quantities = {point["quantity"]: point for point in actor_measurements(result)}
        self.assertEqual(quantities["related_actor_snapshot_speed"]["value"], 5.0)
        self.assertEqual(quantities["related_actor_snapshot_speed"]["unit"], "m/s")

    def test_actor_record_mismatch_or_conflict_never_yields_measurements(self):
        observation, valid = native_record()
        for field, value, level in (
            ("route_time_us", 99_999, "frame"),
            ("observation_id", "obs:103", "capture"),
            ("ego_actor_id", 2, "world_context"),
            ("coordinate_frame", "tfv6_plan_ego", "world_context"),
            ("source", "SyntheticCase claimed actor", "world_context"),
        ):
            with self.subTest(field=field):
                clip = deepcopy(valid)
                frame = clip["frames"][0]
                objects = {
                    "frame": frame,
                    "capture": frame["capture"],
                    "world_context": frame["capture"]["world_context"],
                }
                objects[level][field] = value
                result = actor_snapshot([clip], observation, 1, 42)
                self.assertEqual(result["state"], "UNKNOWN")
                self.assertEqual(actor_measurements(result), [])
        self.assertEqual(
            actor_snapshot([valid], observation, 1, 99)["state"], "UNKNOWN"
        )
        conflicting = deepcopy(valid)
        conflicting["clip_id"] = "different"
        conflicting["frames"][0]["capture"]["world_context"]["actors"][0][
            "distance_m"
        ] = 7.0
        result = actor_snapshot([valid, conflicting], observation, 1, 42)
        self.assertEqual(result["reason"], "conflicting_same_frame_actor_context")
        self.assertEqual(actor_measurements(result), [])
