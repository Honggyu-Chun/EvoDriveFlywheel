"""Check real §84 evidence, scoped access and independent unknowns."""

from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_actual_statistics import MANAGER, REFERENCE, TRAIN, pinned
from phase6_lead_retrieval import LEAD, SOURCES, VIEWS, anchor_index, candidate_reference, comparison, held_files, inventory
from phase6_ingest import TRANSFER_ROOT
from phase6_native_capture import DEV10_STORE


@unittest.skipUnless(os.environ.get("EVO_TEST_INDEPENDENT_REAL"), "requires the approved Dev10 and TRAIN statistics handoffs")
class ActualStatisticsTests(unittest.TestCase):
    def test_pinned_handoff_rejects_unapproved_hash(self):
        with self.assertRaisesRegex(ValueError, "해시"):
            pinned(MANAGER, "manager-dev10-first-descriptive.json", "0"*64)

    def test_official_scope_and_denominator(self):
        origin = "https://statistics.test"
        with TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="dev10-stats-") as scratch:
            auth = {"username": "stats-check", "password_hash": generate_password_hash("test-password"), "secret_key": "verification"}
            expert = Path(scratch) / "expert"
            app = create_app(expert, "stats-check", auth, "verification", pilot_native_capture_root=DEV10_STORE)
            client = app.test_client()
            route = "/api/evaluation-statistics"
            self.assertEqual(client.get(route, base_url=origin).status_code, 401)
            self.assertEqual(client.post("/api/login", base_url=origin,
                                         json={"username":auth["username"],"password":"test-password"}).status_code, 200)
            self.assertEqual(client.post(route, base_url=origin, json={}).status_code, 405)
            self.assertEqual(client.get(route+"?batch=other", base_url=origin).status_code, 400)
            result = client.get(route, base_url=origin)
            self.assertEqual(result.status_code, 200, result.get_data(as_text=True))
            data = result.json
            self.assertEqual((data["route_total"],data["route_counts"]), (10,{"SUCCESS":7,"FAILURE":2,"EXECUTION_ERROR":1}))
            self.assertEqual(data["ego_speed_bin_edges_mps"], [0,2.5,5,7.5,10,15])
            self.assertEqual(data["route_median_speed"]["SUCCESS"]["hist"],[0,2,4,1,0,0])
            self.assertEqual(data["route_median_speed"]["FAILURE"]["hist"],[0,0,1,1,0,0])
            self.assertEqual(len(data["scenario_weather"]),10)
            self.assertEqual(data["activation"],{"world_frames":7975,"active_world_frames":6683,"event_link_rows":1063})
            self.assertEqual(data["evidence_counts"],{"complete":7,"partial":3})
            self.assertEqual(data["failure_counts"],{"COLLISION_VEHICLE":1,"YIELD_TO_EMERGENCY_VEHICLE":1})
            self.assertTrue(all(item["value"] is None and item["reason"] for item in data["unknown"].values()))
            candidates = data["candidates"]
            self.assertEqual(len(candidates),10)
            self.assertEqual(sorted(row["route"] for row in candidates if row["stage"]=="exact_type"),[17569,25378])
            self.assertTrue(all(row["exposure"] is None and row["training_eligible"] is None for row in candidates))


            self.assertTrue(all(row["dataset_revision"] == LEAD for row in candidates))
            exact = [row for row in candidates if row["stage"] == "exact_type"]
            self.assertTrue(all(row["reference"] is None and row["all_town_logs"] == 0 for row in exact))
            alternatives = [row["reference"] for row in candidates if row["reference"]]
            self.assertEqual(len({row["logical_log_key"] for row in alternatives}), 8)
            for item in alternatives:
                self.assertEqual([view["view"] for view in item["views"]], list(VIEWS))
                for view in item["views"]:
                    self.assertEqual(view["path"], f"logs/{view['view']}/{item['logical_log_key']}")
            inspected = [(row["type"], view) for row in candidates if row["reference"] for view in row["reference"]["views"]
                         if view["metadata_status"] == "verified_archived_observations"]
            self.assertEqual([name for name, _ in inspected], ["ConstructionObstacle", "EnterActorFlow", "StaticCutIn"])
            self.assertTrue(all(view["view"] == VIEWS[0] for _, view in inspected))
            self.assertEqual(sum(len(view["files"]) for _, view in inspected), 11)
            self.assertEqual([[item["observation_time_us"] for item in view["observations"]] for _, view in inspected],
                             [[12_300_000, 19_050_000], [7_050_000, 11_300_000], [6_850_000, 17_550_000]])
            self.assertTrue(all(view["files"] is view["observations"] is None for row in alternatives for view in row["views"]
                                if view["metadata_status"] == "inventory_only"))
            for row in candidates:
                proof = row["comparison"]
                self.assertTrue(all(proof[key] is None and proof["missing_reasons"][key] for key in proof if key != "missing_reasons"))
            for private in ("sync_uuid", "local_path", "/home/", "https://"):
                self.assertNotIn(private, json.dumps(candidates))


@unittest.skipUnless(os.environ.get("EVO_TEST_INDEPENDENT_REAL"), "requires the approved LEAD statistics handoffs")
class LeadReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def source(key):
            path, digest = SOURCES[key]
            folder, name = path.split("/")
            return pinned(REFERENCE / folder, name, digest)

        report = pinned(TRAIN, "real-failure-retrieval.json", "4a5ccb0b7165105ae6ab9539ca710645294137a506f54607958c2e2211ee2bf6")
        data = json.loads(report)
        cls.logs = inventory(source("inventory"))
        cls.metadata = data["native_metadata"]
        cls.sample = next(row for row in data["candidates"] if row["candidate_type"] == "ConstructionObstacle")
        cls.exact = data["candidates"][0]
        cls.receipts = {"held_anchors": (anchor_index(source("held_anchors")), held_files(source("held_lock")))}

    def test_rejects_forged_key_view_type_revision_and_exact_reference(self):
        row = self.sample
        for edits in (
            {"sample_logical_key": "ConstructionObstacle/Town03_nonexistent"},
            {"sample_view_paths": {VIEWS[0]: row["sample_view_paths"][VIEWS[1]]}},
            {"sample_view_paths": dict.fromkeys(VIEWS, row["sample_view_paths"][VIEWS[0]])},
            {"candidate_type": "StaticCutIn"},
            {"dataset_revision": "f" * 40},
            {"sample_logical_key": next(key for key in self.logs if key.startswith("ConstructionObstacle/")
                                        and key != row["sample_logical_key"])},
        ):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                candidate_reference(row | edits, self.logs, self.metadata["ConstructionObstacle"], self.receipts)
        with self.assertRaises(ValueError):
            candidate_reference(self.exact | {"sample_logical_key": row["sample_logical_key"]}, self.logs, None, self.receipts)

    def test_rejects_foreign_observation_files_and_clocks(self):
        metadata = self.metadata["ConstructionObstacle"]
        variants = [deepcopy(metadata) for _ in range(6)]
        variants[0]["view"] = VIEWS[1]
        variants[1]["source_files"]["sync"]["official_source_path"] = self.metadata["EnterActorFlow"]["source_files"]["sync"]["official_source_path"]
        variants[2]["source_files"]["sync"]["sha256"] = "0" * 64
        variants[3]["observation_anchors"][0] = self.metadata["EnterActorFlow"]["observation_anchors"][0]
        variants[4]["observation_anchors"][0]["sync_row"] += 1
        variants[5]["observation_anchors"][1] = variants[5]["observation_anchors"][0]
        for index, candidate in enumerate(variants):
            with self.subTest(index=index), self.assertRaises(ValueError):
                candidate_reference(self.sample, self.logs, candidate, self.receipts)

    def test_rejects_invented_comparison_values(self):
        for field, value in (("distance_range_m", [0, 1]), ("speed_range_mps", [0, 1]), ("event_reference_time_us", 0),
                             ("official_train_split", "train"), ("dev10_nonoverlap", True)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                comparison(self.sample | {field: value})
