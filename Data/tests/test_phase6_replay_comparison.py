"""Verify scoped replay with CPU seals and the real-reference admission rules."""

from contextlib import nullcontext
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_frozen_sim import STOP_COMMIT
from phase6_ingest import TRANSFER_ROOT
from phase6_live import CARLA
from phase6_native_capture import CAPTURE_ROOT, NativeCaptureStore
from phase6_replay_comparison import compare_reference
from phase6_replay_comparison_fixture import SCOPE, build_cpu_reference

PRIMARY_SHA = "56c78527b4b85d62a6bf3ef227c51ab83737e89fd32a7b6f95c223e72e7ff4a8"
PRIMARY_RUN = "98628ac9d4b856b19e4322502790735b"
PRIMARY_ID = f"000001-{1:032x}"
INFRA_RUN = "76a878d7373d5cf1811ef93df9015fa8"
INFRA_ID = "000001-024f397619604905b9927e894d7259c5"
INFRA_SHA = "24ffe5cd4efa1df0fd5f51d749456dd8c1f073060c3e38b377408cfe3e117680"
ORIGIN = "https://replay-fixture.test"
COMPARE = f"/api/pilot/{PRIMARY_RUN}/{PRIMARY_ID}/{PRIMARY_SHA}/comparison"


class OfficialInventoryComparisonTests(unittest.TestCase):
    """Exercise the CARLA admission branch with in-memory CPU data only."""

    # Expected RouteRecord keys from the pinned evaluator, independent of the admission constant.
    evaluator_keys = (
        "collisions_layout", "collisions_pedestrian", "collisions_vehicle", "red_light", "stop_infraction",
        "outside_route_lanes", "min_speed_infractions", "yield_emergency_vehicle_infractions",
        "scenario_timeouts", "route_dev", "vehicle_blocked", "route_timeout",
    )

    def setUp(self):
        self.inventory = {key: [] for key in self.evaluator_keys}
        self.record = {"status": "Completed", "weather_id": "fixture-weather",
                       "scores": {"score_route": 100, "score_penalty": 1, "score_composed": 100},
                       "infractions": self.inventory, "num_infractions": 0}
        self.route = {"route": 27529, "town": "Town04", "xml_sha256": "fixture-xml"}
        self.run = {"set": "set_a", "manifest_sha256": "fixture-plan", "protocol": {"traffic_manager_seed": 0},
                    "model": {"name": "fixture-model"}}
        self.receipt = {"index_identity": "fixture-index", "official": {"state": "present"},
                        "telemetry": {"state": "complete", "official_event_audit": {"state": "matched"}},
                        "statistics": {"official_route_result_eligible": True}, "producer_lock_sha256": "fixture-lock",
                        "profile": {"mode": "full"}, "evidence": {"state": "complete"}}
        self.artifact = "phase6-evidence/reference.mkv"
        self.first = {"world_frame": 1200, "simulation_time_us": 32000000, "route_time_us": 3000000}
        self.store = Mock()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE events (kind, row);
            CREATE TABLE frames (kind, frame, row);
            CREATE TABLE videos (video, artifact, row);
            CREATE TABLE timeline (video, pts, row);
        """)
        self.db.execute("INSERT INTO frames VALUES ('observations', ?, ?)", (self.first["world_frame"], json.dumps(self.first)))
        self.db.execute("INSERT INTO videos VALUES ('reference', ?, ?)", (self.artifact, '{"state":"complete"}'))
        self.db.execute("INSERT INTO timeline VALUES ('reference', 0, ?)", (json.dumps(self.first),))

    def compare(self):
        def attempt(run_id):
            seal = SimpleNamespace(scope={"evaluation_run_id": run_id, "attempt_id": run_id, "route_id": 27529},
                                   meta={"source_kind": CARLA, "files": {self.artifact: {"sha256": "fixture-video"}}})
            return seal, self.receipt, Path(run_id)

        module = "phase6_replay_comparison."
        self.store.reset_mock()
        with (patch(module + "attempt_facts", side_effect=[
                  (self.run, {"state": "driving_failed", "official_record": {"weather_id": "fixture-weather"}}, self.route),
                  (self.run, {"state": "completed", "official_record": self.record}, self.route)]),
              patch(module + "readable_index", return_value=nullcontext(self.db)),
              patch(module + "verified_artifact") as verified_artifact):
            result = compare_reference(self.store, attempt("primary"), attempt("reference"))
            if result[0] == "confirmed_route_reference":
                verified_artifact.assert_called_once_with(Path("reference"), self.receipt, self.artifact)
            else:
                verified_artifact.assert_not_called()
            return result

    def assert_inventory_rejection(self, reason):
        self.assertEqual(self.compare(), ("unconfirmed", reason, None))
        self.store.index.assert_not_called()

    def test_complete_empty_lists_preserve_actual_comparison_branch(self):
        state, reason, evidence = self.compare()
        self.assertEqual((state, reason), ("confirmed_route_reference", None))
        self.assertEqual((evidence["first_frame"], evidence["video_id"]), (self.first, "reference"))

    def test_missing_inventory_empty_dict_and_any_missing_label(self):
        self.record.pop("infractions")
        self.assert_inventory_rejection("official_infraction_inventory_missing")
        self.record["infractions"] = {}
        self.assert_inventory_rejection("official_infraction_inventory_incomplete")
        for key in self.evaluator_keys:
            with self.subTest(missing=key):
                self.record["infractions"] = {name: messages for name, messages in self.inventory.items() if name != key}
                self.assert_inventory_rejection("official_infraction_inventory_incomplete")

    def test_malformed_container_bucket_and_messages(self):
        for inventory in (None, [], "unknown", dict(self.inventory, route_timeout=0),
                          dict(self.inventory, red_light=None), dict(self.inventory, collisions_vehicle=[{"message": "invalid"}])):
            with self.subTest(inventory=inventory):
                self.record["infractions"] = inventory
                self.assert_inventory_rejection("official_infraction_inventory_malformed")

    def test_missing_and_malformed_official_totals(self):
        self.record.pop("num_infractions")
        self.assert_inventory_rejection("official_infraction_count_missing")
        for count in (False, True, -1, "0", 0.0, None):
            with self.subTest(count=count):
                self.record["num_infractions"] = count
                self.assert_inventory_rejection("official_infraction_count_malformed")

    def test_official_total_must_match_all_list_entries(self):
        self.record["num_infractions"] = 1
        self.assert_inventory_rejection("official_infraction_count_mismatch")
        self.record["infractions"] = dict(self.inventory, collisions_vehicle=["Fixture collision."],
                                          additional_infraction=["Fixture additional infraction."])
        for count in (0, 1, 3):
            with self.subTest(count=count):
                self.record["num_infractions"] = count
                self.assert_inventory_rejection("official_infraction_count_mismatch")
        self.record["num_infractions"] = 2
        self.assert_inventory_rejection("reference_contains_official_infraction")

    def test_completed_score_does_not_override_recorded_infractions(self):
        for key in ("collisions_vehicle", "min_speed_infractions", "additional_infraction"):
            with self.subTest(infraction=key):
                self.record["infractions"] = dict(self.inventory)
                self.record["infractions"][key] = ["Recorded infraction."]
                self.record["num_infractions"] = 1
                self.assert_inventory_rejection("reference_contains_official_infraction")


@unittest.skipUnless(os.environ.get("EVO_TEST_VIDEO_TIERS") and os.environ.get("EVO_TEST_SIM_NATIVE")
                     and os.environ.get("EVO_UI_INFRA"), "requires isolated CPU receipts and actual infra fixture")
class ReplayComparisonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capture_tmp = TemporaryDirectory(dir=CAPTURE_ROOT / "cpu", prefix="reference-suite-")
        cls.addClassCleanup(capture_tmp.cleanup)
        runtime_tmp = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="reference-suite-")
        cls.addClassCleanup(runtime_tmp.cleanup)
        work = Path(runtime_tmp.name)
        tiers = Path(os.environ["EVO_TEST_VIDEO_TIERS"])
        donor = Path(os.environ["EVO_TEST_SIM_NATIVE"]) / PRIMARY_ID
        reference = work / "reference"
        cls.ref_sha = build_cpu_reference(donor, tiers, reference, work)
        capture = NativeCaptureStore(Path(capture_tmp.name))
        for source, digest, revision in ((tiers, PRIMARY_SHA, None), (reference, cls.ref_sha, STOP_COMMIT)):
            report, created = capture.ingest(source, digest, fixture_commit=revision)
            assert created and report["source_kind"] == "cpu_contract_fixture" and not report["statistics_eligible"]
            assert not report["expert_eligible"]
        expert = work / "expert"
        expert.mkdir()
        cls.app = create_app(expert, "fixture", {
            "username": "replay-fixture", "password_hash": generate_password_hash("fixture"), "secret_key": "fixture-only",
        }, "verification", pilot_native_capture_root=capture.root, pilot_native_infra_root=Path(os.environ["EVO_UI_INFRA"]))

    def setUp(self):
        self.client = self.app.test_client()
        self.assertEqual(self.client.post("/api/login", base_url=ORIGIN,
                         json={"username": "replay-fixture", "password": "fixture"}).status_code, 200)

    def get(self, url, client=None):
        return (client or self.client).get(url, base_url=ORIGIN)

    @staticmethod
    def selection(run, attempt, digest):
        return "?" + urlencode({"reference_run": run, "reference_attempt": attempt, "reference_sha": digest})

    def test_scoped_event_pages_and_exact_actor(self):
        args = urlencode({"run": PRIMARY_RUN, "attempt": PRIMARY_ID, "sha": PRIMARY_SHA, "limit": 1})
        path = f"/api/failure-queue/attempt?{args}"
        self.assertEqual(self.get(path, self.app.test_client()).status_code, 401)
        result = []
        for offset in (0, 1):
            response = self.get(path + f"&offset={offset}")
            self.assertEqual(response.status_code, 200)
            page = response.get_json()
            self.assertEqual((page["total"], page["manifest_sha256"]), (2, PRIMARY_SHA))
            item, = page["groups"]
            scope = self.get(item["verify_url"]).get_json()
            self.assertEqual((scope["event_id"], scope["actor_id"], scope["event_anchor"]), (
                item["event_id"], item["actor_id"], item["event_anchor"]))
            self.assertEqual(item["evidence"]["status"], "partial")
            result.append((item["event_anchor"]["world_frame"], item["actor_id"]))
        self.assertEqual(result, [(200, 9), (205, 42)])
        self.assertEqual(self.get(path.replace(PRIMARY_SHA, "a" * 64)).status_code, 409)
        self.assertEqual(self.get(path + "&actor=9").status_code, 400)
        self.assertEqual(self.get(path.replace(PRIMARY_RUN, INFRA_RUN).replace(PRIMARY_ID, INFRA_ID)
                                  .replace(PRIMARY_SHA, INFRA_SHA)).status_code, 404)

    def test_independent_reference_and_fail_closed_selection(self):
        before = self.get(COMPARE)
        self.assertEqual(before.status_code, 200)
        self.assertNotIn("evidence", before.get_json())
        selected = COMPARE + self.selection(SCOPE["evaluation_run_id"], SCOPE["attempt_id"], self.ref_sha)
        response = self.get(selected)
        self.assertEqual(response.status_code, 200)
        report = response.get_json()
        self.assertEqual((report["state"], report["reference"]["manifest_sha256"]), ("synthetic_reference", self.ref_sha))
        evidence = report["evidence"]
        self.assertEqual(evidence["first_frame"], {"world_frame": 1200, "simulation_time_us": 32000000, "route_time_us": 3000000})
        timeline = self.get(evidence["timeline_url"] + "?compact=1").get_json()["frames"]
        self.assertEqual((timeline[1]["pts"], timeline[1]["world_frame"], timeline[1]["simulation_time_us"]), (50, 1201, 32050000))
        status = self.get(evidence["attempt_url"]).get_json()
        self.assertFalse(status["statistics_eligible"])
        self.assertFalse(status["expert_eligible"])
        self.assertEqual(self.get(selected, self.app.test_client()).status_code, 401)
        self.assertEqual(self.get(evidence["original_url"], self.app.test_client()).status_code, 401)
        self.assertEqual(self.get(selected.replace(self.ref_sha, "b" * 64)).status_code, 409)
        self.assertEqual(self.get(COMPARE + "?reference_run=" + SCOPE["evaluation_run_id"]).status_code, 400)
        for select, reason in ((self.selection(INFRA_RUN, INFRA_ID, INFRA_SHA), "infrastructure_or_telemetry_missing"),
                               (self.selection(PRIMARY_RUN, PRIMARY_ID, PRIMARY_SHA), "same_attempt")):
            refused = self.get(COMPARE + select).get_json()
            self.assertEqual((refused["state"], refused["reason"], refused["evidence"]), ("unconfirmed", reason, None))
