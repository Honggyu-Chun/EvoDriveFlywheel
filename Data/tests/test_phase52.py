"""Fail-closed checks for Phase 5.2 deployment, Slurm and train contracts."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploy import (
    LEAD_REVISION,
    PY123D_REVISION,
    active_replica,
    canonical,
    export_bundle,
    import_bundle,
)
from publication import scene_id
from raw import MANIFEST, inventory, sha256, write_json
from store import POLICY, Repository, dumps


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "TFv6/tools"))
from rank_contract import check_placements, rank_placement  # noqa: E402


class ProfileTests(unittest.TestCase):
    def test_profile_rejects_invalid_resources(self):
        script = ROOT / "TFv6/tools/submit_training.sh"
        for profile, extra in (
            ("unknown", []),
            ("main-8gpu", ["--partition", "gpu"]),
            ("main-8gpu", ["--gres-type", "a5000"]),
            ("main-8gpu", ["--gpus", "4", "--tasks", "2"]),
            ("main-8gpu", ["--gpus", "3"]),
            ("validation-3gpu", ["--p2p", "auto"]),
        ):
            with self.subTest(profile=profile, extra=extra):
                rejected = subprocess.run(
                    [
                        script,
                        profile,
                        "official",
                        "TFv6/phase4-local/test",
                        "--dry-run",
                        *extra,
                    ],
                    capture_output=True,
                )
                self.assertEqual(rejected.returncode, 2)

    def test_profile_accepts_supported_counts(self):
        for profile, counts, typed_gres in (
            ("main-8gpu", (1, 2, 4, 8), "rtx_a5000"),
            ("validation-3gpu", (1, 2, 3), "a5000"),
        ):
            for count in counts:
                result = subprocess.check_output(
                    [
                        ROOT / "TFv6/tools/submit_training.sh",
                        profile,
                        "official",
                        "TFv6/phase4-local/test",
                        "--gpus",
                        str(count),
                        "--dry-run",
                    ],
                    text=True,
                )
                self.assertIn(f"--gres=gpu:{typed_gres}:{count}", result)

    def test_rank_world_and_duplicate_gpu(self):
        env = {
            "SLURM_JOB_ID": "17",
            "SLURM_STEP_ID": "0",
            "SLURM_PROCID": "1",
            "SLURM_LOCALID": "1",
            "SLURM_NTASKS": "2",
            "SLURM_JOB_NUM_NODES": "1",
            "SLURM_STEP_GPUS": "4,5",
            "CUDA_VISIBLE_DEVICES": "0,1",
        }
        self.assertEqual(rank_placement(env, 2, 2), (1, 1))
        self.assertEqual(
            rank_placement(
                {
                    **env,
                    "CUDA_VISIBLE_DEVICES": "",
                    "SLURM_STEP_GPUS": "",
                    "SLURM_JOB_GPUS": "4,5",
                },
                2,
                2,
            ),
            (1, 1),
        )
        with self.assertRaisesRegex(ValueError, "ranks must match"):
            rank_placement({**env, "SLURM_NTASKS": "4"}, 2, 2)
        with self.assertRaisesRegex(ValueError, "Per-task GPU masking"):
            rank_placement(env, 2, 1)
        with self.assertRaisesRegex(ValueError, "step GRES"):
            rank_placement({**env, "SLURM_STEP_GPUS": "4,4"}, 2, 2)
        with self.assertRaisesRegex(ValueError, "same GPU UUID"):
            check_placements(
                [{"rank": 0, "gpu_uuid": "x"}, {"rank": 1, "gpu_uuid": "x"}], 2
            )


class DeploymentTests(unittest.TestCase):
    collection = "0" * 32
    version = "v0001"
    purpose = "verification"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.base = self.temp / "canonical"
        self.replica = self.temp / "replica"
        repo = Repository(self.base)
        self.raw = self.base / "raw" / self.collection
        self.raw.mkdir(parents=True)
        (self.raw / "config.yaml").write_text("{}\n")
        (self.raw / "map.arrow").write_bytes(b"fixture only")
        write_json(
            self.raw / MANIFEST,
            {
                "collection_id": self.collection,
                "writer_closed": True,
                "files": inventory(self.raw),
                "lead_revision": LEAD_REVISION,
                "py123d_revision": PY123D_REVISION,
                "map": "map.arrow",
                "carla_version": "0.9.16",
            },
        )
        self.quality = self.base / "quality_reports" / f"{self.collection}.json"
        self.quality.parent.mkdir()
        self.identity = scene_id("episode", "log", 1, "normal_view")
        write_json(
            self.quality,
            {
                "collection_id": self.collection,
                "episode_id": "episode",
                "source_hash": sha256(self.raw / MANIFEST),
                "policy_sha256": sha256(POLICY),
                "episode_status": "PASS",
                "group": "route",
                "spec": {"route_path": "dir/scenario/route.xml", "town": "Town01"},
                "scenes": [
                    {
                        "id": self.identity,
                        "log": "log",
                        "anchor_us": 1,
                        "view": "normal_view",
                        "status": "PASS",
                        "taxonomy": {},
                    }
                ],
            },
        )
        revision = repo.edit(
            self.collection,
            0,
            "fixture",
            kind="episode",
            target="episode",
            action="approve_pass",
            purpose=self.purpose,
            reason="fixture",
        )
        result = repo.publish(
            {self.collection: "train"},
            revision,
            "fixture",
            "fixture",
            purpose=self.purpose,
        )
        self.repo = repo
        self.key = (self.purpose, self.version, result["sha256"])
        self.bundle = self.temp / "bundle"
        self.bundle_sha = export_bundle(self.base, self.bundle, *self.key)

    def test_round_trip_and_reuse_existing_collection(self):
        with patch("deploy.check_exact_scenes") as check:
            first = import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha)
            shutil.rmtree(self.bundle / "raw")
            self.assertEqual(
                import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha),
                first,
            )
        self.assertEqual(check.call_count, 2)
        _, _, selection, _ = active_replica(self.replica, *self.key, self.bundle_sha)
        self.assertEqual([row["id"] for row in selection["train"]], [self.identity])
        self.assertEqual(selection["validation"], [])
        self.assertFalse((self.replica / "reviews").exists())

    def test_missing_or_corrupt_raw_prevents_activation(self):
        payload = self.bundle / "raw" / self.collection / "map.arrow"
        payload.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "inventory"):
            import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha)
        shutil.rmtree(self.bundle / "raw")
        with self.assertRaises(FileNotFoundError):
            import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha)
        self.assertFalse(
            (self.replica / "deployments" / self.purpose / self.version).exists()
        )

    def test_existing_collection_mismatch_is_never_overwritten(self):
        target = self.replica / "deployments" / "raw" / self.collection
        shutil.copytree(self.raw, target)
        (target / "map.arrow").write_bytes(b"conflict")
        with self.assertRaisesRegex(ValueError, "inventory"):
            import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha)
        self.assertEqual((target / "map.arrow").read_bytes(), b"conflict")

    def test_modified_selection_and_purpose_rejected(self):
        with self.assertRaisesRegex(ValueError, "identity"):
            import_bundle(
                self.replica, self.bundle, "research", *self.key[1:], self.bundle_sha
            )
        (self.bundle / "publication" / "train_scenes.jsonl").write_text("")
        with self.assertRaisesRegex(ValueError, "Mutated train"):
            import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha)

    def test_stale_report_and_later_exclusion_rejected(self):
        self.quality.write_text(self.quality.read_text() + "\n")
        with self.assertRaisesRegex(ValueError, "approval is stale"):
            canonical(self.base, *self.key)
        self.quality.write_text(self.quality.read_text().removesuffix("\n"))
        with self.repo.session() as db:
            revision = self.repo.revision(db)
        self.repo.edit(
            self.collection,
            revision,
            "fixture",
            kind="scene",
            target=self.identity,
            action="exclude",
            reason="later restriction",
            purpose=self.purpose,
        )
        with self.assertRaisesRegex(ValueError, "blocks previously selected"):
            canonical(self.base, *self.key)

    def test_missing_metadata_and_unexpected_payload_prevent_activation(self):
        (self.bundle / "publication" / "summary.json").unlink()
        with self.assertRaisesRegex(ValueError, "Missing publication file"):
            import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha)
        shutil.copyfile(
            self.base / "verification" / self.version / "summary.json",
            self.bundle / "publication" / "summary.json",
        )
        (self.bundle / "publication" / "other.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Unexpected files"):
            import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha)

    def test_manifest_mutation_and_explicit_restriction(self):
        path = self.bundle / "publication" / "manifest.json"
        path.write_text(path.read_text() + " ")
        with self.assertRaisesRegex(ValueError, "publication|Publication"):
            import_bundle(self.replica, self.bundle, *self.key, self.bundle_sha)
        restriction = (
            self.base / "deployment_blocks" / self.purpose / f"{self.version}.json"
        )
        restriction.parent.mkdir(parents=True)
        restriction.write_text(dumps({"reason": "test"}))
        with self.assertRaisesRegex(ValueError, "restricted"):
            canonical(self.base, *self.key)


class TrainingTests(unittest.TestCase):
    def test_batch_selection_and_complete_window(self):
        from main_training import batches_per_epoch, check_batch

        for size in (0, 7):
            with self.assertRaisesRegex(ValueError, "complete effective batch"):
                batches_per_epoch(size, 4, 2)
        self.assertEqual(batches_per_epoch(13, 4, 2), 2)
        approved = {"train": "normal_view"}
        for identity, view in (
            ("validation", "normal_view"),
            ("train", "perturbated_view"),
        ):
            with self.assertRaisesRegex(ValueError, "outside its pinned split"):
                check_batch(
                    {"approved_scene_id": [identity], "approved_view": [view]}, approved
                )

    def test_sampler_resumes_after_consumed_batch(self):
        from main_training import RestartLoader, RestartSampler

        dataset = list(range(16))

        def make_loader():
            sampler = RestartSampler(
                dataset,
                num_replicas=2,
                rank=0,
                shuffle=True,
                seed=42,
                drop_last=True,
            )
            return RestartLoader(
                dataset, sampler=sampler, batch_size=2, epoch_batches=4
            )

        original = make_loader()
        original.sampler.set_epoch(7)
        expected = [batch.tolist() for batch in original]
        original.batches_consumed = 2
        resumed = make_loader()
        resumed.load_state_dict(original.state_dict())
        self.assertEqual([batch.tolist() for batch in resumed], expected[2:])

    def test_cache_cannot_override_pinned_view(self):
        from samples import ExactScenes

        loader = ExactScenes([("scene", None, 0, "normal_view")])
        with self.assertRaisesRegex(ValueError, "View does not match"):
            loader.read(0, True, None)

    def test_resume_rejects_corruption_and_dataset_change(self):
        import torch
        from main_training import check_resume

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "last.ckpt"
            contract = {"version": "v0001", "manifest_sha256": "pinned"}
            torch.save(
                {
                    "evodrive_contract": contract,
                    "global_step": 2,
                    "evodrive_rng": [0],
                    "state_dict": {"weight": torch.ones(1)},
                    "optimizer_states": [{}],
                    "lr_schedulers": [{}],
                    "loops": {"fit": {}},
                },
                path,
            )
            digest = sha256(path)
            self.assertEqual(check_resume(path, digest, contract), 2)
            with self.assertRaisesRegex(ValueError, "manifest or training"):
                check_resume(path, digest, {**contract, "version": "v0002"})
            path.write_bytes(b"broken")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                check_resume(path, digest, contract)


if __name__ == "__main__":
    unittest.main()
