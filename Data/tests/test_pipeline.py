"""Exercise policy and manifests with a detached copy of a real sealed log."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from dashboard import create_app
from expert import inspect as inspect_expert
from integrity import inspect as inspect_integrity
from quality import check, episode_group
from raw import MANIFEST, read_json, sha256, verify, write_json
from store import Repository, sync_path
from taxonomy import events as label_events
from train import dataset_for, parse_pinned
from samples import config_for


ROOT = Path(__file__).resolve().parents[2]


class EvidenceTests(unittest.TestCase):
    def test_related_route_geometry_groups_weather_and_ids(self):
        spec = {
            "town": "Town01",
            "waypoints": [
                {"x": "1", "y": "2", "z": "0"},
                {"x": "3", "y": "4", "z": "0"},
            ],
        }
        different_xml = {
            **spec,
            "route_id": "22",
            "weather": ["rain"],
            "waypoints": list(reversed(spec["waypoints"])),
        }
        self.assertEqual(episode_group(spec), episode_group(different_xml))
        self.assertNotEqual(
            episode_group(spec), episode_group({**spec, "town": "Town02"})
        )

    def test_missing_criteria_are_not_a_pass(self):
        status, _ = inspect_expert(
            {"scores": {"score_route": 100}}, [{"ego": {"velocity": [0, 0, 0]}}]
        )
        self.assertEqual(status, "NOT TESTED")

    def test_stop_and_go_requires_consecutive_still_ticks(self):
        for velocities, expected in [
            ([2, 0.2, *([0.9] * 11), 1.2], 0),
            ([2, *([0.2] * 11), 0.9, 1.2], 1),
        ]:
            ticks = {
                step * 50_000: {"ego": {"velocity": [speed, 0]}}
                for step, speed in enumerate(velocities)
            }
            self.assertEqual(len(label_events({}, ticks)), expected)


@unittest.skipUnless(
    os.environ.get("EVO_TEST_RAW"), "Set EVO_TEST_RAW to a real sealed root"
)
class RealCollectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = Path(os.environ["EVO_TEST_RAW"]).resolve()
        cls.report = check(cls.src)
        cls.collection = cls.report["collection_id"]
        cls.scenes = [row for row in cls.report["scenes"] if row["status"] == "PASS"]
        cls.tails = [row for row in cls.report["scenes"] if row["structural_exclusion"]]
        assert cls.scenes and cls.tails

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "CARLA/runs/phase5")
        self.root = Path(self.temp.name)
        self.raw = self.root / "raw" / self.collection
        shutil.copytree(self.src, self.raw)
        self.report_path = self.root / "quality_reports" / f"{self.collection}.json"
        self.report_path.parent.mkdir()
        write_json(self.report_path, self.report)
        self.repo = Repository(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def approve(self):
        return self.repo.edit(
            self.collection,
            0,
            "test-verifier",
            kind="episode",
            target=self.collection,
            action="approve_pass",
            reason="Verification isolated from research versions",
            purpose="verification",
        )

    def publish(self, revision, **kwargs):
        return self.repo.publish(
            {self.collection: "train"},
            revision,
            "test-verifier",
            "Contract test",
            "verification",
            **kwargs,
        )

    def pinned(self, version):
        return parse_pinned(
            self.repo, version["version"], "verification", version["sha256"], "train"
        )

    def test_exact_ids_exclusion_and_later_edits(self):
        revision = self.approve()
        identity = self.scenes[0]["id"]
        revision = self.repo.edit(
            self.collection,
            revision,
            "test-verifier",
            kind="scene",
            target=identity,
            action="exclude",
            reason="Test",
            purpose="verification",
        )
        version = self.publish(revision)
        manifest, lists = self.pinned(version)
        rows = lists["train"]
        self.assertNotIn(identity, {row["id"] for row in rows})
        dataset = dataset_for(self.repo, manifest, rows, config_for(self.raw))
        self.assertEqual(
            [dataset[i].extras["approved_scene_id"] for i in range(len(dataset))],
            [row["id"] for row in rows],
        )
        self.repo.edit(
            self.collection,
            revision,
            "test-verifier",
            kind="episode",
            target=self.collection,
            action="exclude",
            purpose="verification",
        )
        self.assertEqual(self.pinned(version)[1]["train"], rows)
        self.assertFalse((self.root / "current.json").exists())
        self.assertEqual(
            sha256(
                self.root
                / "quality_archive"
                / f"{manifest['sources'][self.collection]['quality_hash']}.json"
            ),
            manifest["sources"][self.collection]["quality_hash"],
        )

    def test_reject_unapproved_empty_duplicate_wrong_hash_and_tail(self):
        with self.assertRaisesRegex(ValueError, "No approved"):
            self.publish(0)
        revision = self.approve()
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.publish(revision, optional_ids=[self.scenes[0]["id"]] * 2)
        with self.assertRaises(ValueError):
            self.publish(revision, optional_ids=[self.tails[0]["id"]])
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.publish(0)
        with self.assertRaisesRegex(ValueError, "Preview selection"):
            self.publish(revision, expected_selection="0" * 64)
        with self.assertRaisesRegex(ValueError, "NOT TESTED"):
            self.repo.edit(
                self.collection,
                revision,
                "test-verifier",
                kind="scene",
                target=self.tails[0]["id"],
                action="approve",
                purpose="verification",
            )
        version = self.publish(revision)
        with self.assertRaisesRegex(ValueError, "registered"):
            self.pinned({**version, "sha256": "a" * 64})
        self.report_path.write_text(self.report_path.read_text() + "\n")
        with self.assertRaisesRegex(ValueError, "Revalidated"):
            self.pinned(version)
        with self.assertRaisesRegex(ValueError, "another quality report"):
            self.repo.restore(
                self.collection, revision, 1, "test-verifier", "verification"
            )

    def test_detect_modified_ipc_and_reject_path_escape(self):
        first = next(self.raw.rglob("camera.pcam_f0.arrow"))
        with first.open("r+b") as handle:
            handle.write(b"BROKEN")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            verify(self.raw, sha256(self.raw / MANIFEST))
        outside = self.root / "outside"
        outside.mkdir()
        misleading = self.root / "misleading"
        misleading.mkdir()
        (misleading / "reviews").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symbolic links"):
            Repository(misleading)

    def test_interval_exclusion_is_inherited_and_clear_restores_prior_selection(self):
        revision = self.approve()
        anchor = self.scenes[0]["anchor_us"]
        interval = f"{anchor}-{anchor}"
        revision = self.repo.edit(
            self.collection,
            revision,
            "test-verifier",
            kind="interval",
            target=interval,
            action="exclude",
            purpose="verification",
            payload={"start_us": anchor, "end_us": anchor},
        )
        version = self.publish(revision)
        _, lists = self.pinned(version)
        self.assertTrue(all(row["anchor_us"] != anchor for row in lists["train"]))
        self.repo.edit(
            self.collection,
            revision,
            "test-verifier",
            kind="interval",
            target=interval,
            action="clear",
            purpose="verification",
            payload={"start_us": anchor, "end_us": anchor},
        )
        with self.repo.session() as db:
            report, _ = self.repo.evaluate(db, self.collection, "verification")
        self.assertTrue(
            any(
                row["eligible"] and row["anchor_us"] == anchor
                for row in report["scenes"]
            )
        )

    def test_api_raw_camera_and_backend_blocks_hard_failure(self):
        app = create_app(
            self.root,
            "technical-verification",
            {
                "username": "verifier",
                "password_hash": generate_password_hash("fixture"),
                "secret_key": "test-signing-key",
            },
            "verification",
        )
        client = app.test_client()
        self.assertEqual(
            client.get(
                "/api/collections", headers={"Authorization": "Bearer unit-token"}
            ).status_code,
            401,
        )
        self.assertEqual(client.get("/api/collections").status_code, 401)
        base_url = "https://dashboard.example"
        credentials = {"username": "verifier", "password": "fixture"}
        for origin, body, status in [
            ("https://example.net", credentials, 403),
            (base_url, {**credentials, "password": "incorrect"}, 401),
            (base_url, credentials, 200),
        ]:
            login = client.post(
                "/api/login", base_url=base_url, headers={"Origin": origin}, json=body
            )
            self.assertEqual(login.status_code, status)
        self.assertIn("Secure", login.headers["Set-Cookie"])
        self.assertIn("HttpOnly", login.headers["Set-Cookie"])
        row = self.scenes[0]
        path = f"/api/scene/{self.collection}/{row['anchor_us']}/{row['view']}"
        image = client.get(f"{path}/image/camera/pcam_f0", base_url=base_url)
        self.assertEqual(
            (image.status_code, image.mimetype, image.data[:2]),
            (200, "image/jpeg", b"\xff\xd8"),
        )
        self.assertEqual(image.headers["X-Evo-Scene-ID"], row["id"])
        scene = client.get(path, base_url=base_url)
        self.assertEqual(scene.status_code, 200, scene.get_data(as_text=True)[:250])
        self.assertEqual(scene.json["scene_id"], row["id"])
        self.assertEqual(len(scene.json["temporal_waypoints"]), 8)
        dependent = read_json(self.report_path)
        dependent["episode_status"] = "FAIL"
        self.report_path.write_text(json.dumps(dependent))
        response = client.post(
            f"/api/collection/{self.collection}/review",
            base_url=base_url,
            json={
                "revision": 0,
                "kind": "episode",
                "target": self.collection,
                "action": "approve",
                "quality_hash": sha256(self.report_path),
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("block approval", response.json["error"])
        self.assertEqual(
            client.post("/api/logout", base_url=base_url, json={}).status_code, 200
        )
        self.assertEqual(
            client.get("/api/collections", base_url=base_url).status_code, 401
        )

    def test_individual_camera_capture_drift_marks_only_its_anchor(self):
        manifest = read_json(self.raw / MANIFEST)
        with (self.raw / "events.jsonl").open(encoding="utf-8") as stream:
            events = [json.loads(line) for line in stream]
        ticks = {
            row["expert_step"] * 50_000: row for row in events if row["event"] == "tick"
        }
        anchor = self.scenes[0]["anchor_us"]
        ticks[anchor]["sensor_frames"]["rgb_1"] -= 1
        result = inspect_integrity(self.raw, manifest, ticks)
        self.assertIn("rgb_1 not aligned", result["errors"][anchor][0])
        self.assertEqual(set(result["errors"]), {anchor})

    def test_failed_write_and_interrupted_publication_are_visible_after_reopen(self):
        revision = self.approve()
        with patch("store.write_json", side_effect=OSError("Disk write failed")):
            with self.assertRaisesRegex(OSError, "Disk write"):
                self.publish(revision)

        def interrupt(path):
            if path == self.root / "verification":
                raise OSError("Stopped after directory rename")
            sync_path(path)

        with patch("store.sync_path", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "after directory rename"):
                self.publish(revision)
        reopened = Repository(self.root)
        result = reopened.publication_health()
        self.assertEqual(result["versions"], [])
        self.assertEqual(len(result["issues"]), 2)
        self.assertTrue(
            all(item["kind"] == "unfinished_publication" for item in result["issues"])
        )

        with ThreadPoolExecutor(2) as workers:
            editions = list(workers.map(self.publish, [revision, revision]))
        self.assertEqual({row["version"] for row in editions}, {"v0002", "v0003"})
        self.assertEqual(len(reopened.publication_health()["versions"]), 2)

    def test_current_selection_recovers_after_registered_manifest(self):
        revision = self.repo.edit(
            self.collection,
            0,
            "test-verifier",
            kind="episode",
            target=self.collection,
            action="approve_pass",
            reason="Isolated publication fault fixture",
            purpose="research",
        )
        original = os.replace

        def interrupt(src, dst):
            if dst == self.root / "current.json":
                raise OSError("Current pointer write failed")
            return original(src, dst)

        with patch("store.os.replace", side_effect=interrupt):
            saved = self.repo.publish(
                {self.collection: "train"},
                revision,
                "test-verifier",
                "Isolated publication fault fixture",
            )
        self.assertTrue(saved["current_pending"])
        reopened = Repository(self.root)
        condition = reopened.publication_health()
        self.assertIsNone(condition["current"])
        self.assertEqual(condition["issues"][0]["kind"], "current_pending")
        self.assertTrue(condition["versions"][0]["available"])
        reopened.set_current(saved["version"], saved["sha256"])
        self.assertEqual(
            reopened.publication_health()["current"]["version"], saved["version"]
        )
        self.assertEqual(reopened.publication_health()["issues"], [])


if __name__ == "__main__":
    unittest.main()
