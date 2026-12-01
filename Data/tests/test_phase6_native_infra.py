"""Exercise native infrastructure intake with two received real error Attempts."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_analysis import analyze_fixture, normalize_encounters
from phase6_ingest import Conflict, INCOMING, load_bundle
from phase6_live import CARLA
from phase6_native_infra import BUNDLE, FLAGS, LOCK_SCHEMA, NATIVE_ROOT, NativeInfraStore


BATCH = "aa18f4a3572a484bbd5fa5b64c0a0de7"
PRODUCER = "0775cfc3edc5b6aa75593599bd1e5e73f17abd7e"
BUNDLES = {
    27529: ("76a878d7373d5cf1811ef93df9015fa8", "000001-024f397619604905b9927e894d7259c5",
            "24ffe5cd4efa1df0fd5f51d749456dd8c1f073060c3e38b377408cfe3e117680"),
    25975: ("30ed3f6c44f45be0abbca1f1c634fe70", "000001-592c4ce070bf45d78e428ef006b0cc64",
            "5f19c05c47f624e8ac74ae4dce49b726047cfd83caaa3aaabf2ee139538843d7"),
}


@unittest.skipUnless(os.environ.get("EVO_TEST_SIM_INFRA") == "1", "requires both Manager-attested Set A error bundles")
class NativeInfraTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(NATIVE_ROOT.resolve(), NATIVE_ROOT)
        NATIVE_ROOT.mkdir(mode=0o700, exist_ok=True)
        root = TemporaryDirectory(dir=NATIVE_ROOT, prefix=".infra-tests-")
        self.addCleanup(root.cleanup)
        incoming = TemporaryDirectory(dir=INCOMING, prefix=".infra-tests-")
        self.addCleanup(incoming.cleanup)
        self.root, self.incoming = Path(root.name), Path(incoming.name)
        store = self.root / BATCH
        store.mkdir()
        self.store = NativeInfraStore(store)

    def original(self, route):
        return INCOMING / f"sim-smoke-aa18f4a3-{route}"

    def attestation(self, route, *, overrides=None):
        run, attempt, seal = BUNDLES[route]
        data = {
            "schema": LOCK_SCHEMA, "source_kind": CARLA, "bundle_type": BUNDLE, "producer_commit": PRODUCER,
            "evaluation_batch_id": BATCH, "evaluation_run_id": run, "attempt_id": attempt, "route_id": route,
            "manifest_sha256": seal, "bundle_bytes": 4012,
            "reported_failure": {"source": "manager_handoff", "component": "_setup_simulation", "timeout_seconds": 180,
                                 "reason": "CARLA RPC timeout"},
        }
        data.update(overrides or {})
        raw = json.dumps(data).encode()
        path = self.root / f"{route}-verification-lock.json"
        path.write_bytes(raw)
        return path, sha256(raw).hexdigest()

    def ingest(self, route):
        return self.store.ingest(self.original(route), BUNDLES[route][2], *self.attestation(route))

    def test_real_batch_originals_idempotence_and_exclusions(self):
        for route, (run, attempt, seal) in BUNDLES.items():
            result, created = self.ingest(route)
            self.assertTrue(created)
            self.assertEqual(self.ingest(route), (result, False))
            self.assertEqual(result["bundle_bytes"], 4012)
            self.assertEqual(result["execution_state"], "infrastructure_error")
            self.assertEqual(result["outcome"]["reason"], "missing_or_ambiguous_official_checkpoint")
            self.assertEqual(result["reported_failure"]["timeout_seconds"], 180)
            self.assertEqual(result["official"]["state"], "missing_error")
            self.assertEqual(result["telemetry"]["reason"], "capture_manifest_missing")
            self.assertEqual(result["evidence"]["state"], "not_requested")
            self.assertIsNone(result["outcome"]["official_record"])
            self.assertTrue(all(result["statistics"][flag] is False for flag in FLAGS))
            self.assertEqual((result["public_result_eligible"], result["statistics_eligible"], result["expert_eligible"]),
                             (False, False, False))
            folder = self.store.read(run, attempt, seal)[2]
            self.assertEqual({p.name for p in folder.iterdir()}, {"manifest.json", "run.json", "attempt.json", "outcome.json"})
            for source in self.original(route).iterdir():
                self.assertEqual((folder / source.name).read_bytes(), source.read_bytes())
            with self.assertRaisesRegex(ValueError, "Pilot source"):
                load_bundle(folder, seal)
            with self.assertRaisesRegex(ValueError, "only explicit non-research fixtures"):
                analyze_fixture(result)
        batch = self.store.batch(BATCH)
        self.assertEqual((batch["batch_state"], batch["received_attempts"], batch["infrastructure_errors"]),
                         ("infrastructure_error", 2, 2))
        self.assertEqual([row["route_id"] for row in batch["attempts"]], [27529, 25975])

    def changed_source(self, route):
        new = self.incoming / str(route)
        shutil.copytree(self.original(route), new)
        for file in new.iterdir():
            file.chmod(0o600)
        return new

    def test_conflicts_modified_payload_and_unauthorized_binding(self):
        route = 27529
        _, _, expected = BUNDLES[route]
        source = self.changed_source(route)
        lock = self.attestation(route)
        with self.assertRaisesRegex(ValueError, "lock SHA-256"):
            self.store.ingest(source, expected, lock[0], "f" * 64)
        foreign = self.attestation(route, overrides={"evaluation_run_id": BUNDLES[25975][0]})
        with self.assertRaisesRegex(ValueError, "does not bind"):
            self.store.ingest(source, expected, *foreign)
        lock = self.attestation(route)
        outcome = source / "outcome.json"
        original = outcome.read_bytes()
        outcome.write_bytes(original.replace(b'infrastructure_error', b'infrastructure_false', 1))
        with self.assertRaisesRegex(ValueError, "artifact hash mismatch"):
            self.store.ingest(source, expected, *lock)
        self.assertEqual(self.store.batch(BATCH)["received_attempts"], 0)
        outcome.write_bytes(original)
        self.ingest(route)
        manifest = source / "manifest.json"
        manifest_raw = manifest.read_bytes()
        promoted = json.loads(manifest_raw)
        promoted["statistics"]["final_statistics_eligible"] = True
        promoted_raw = json.dumps(promoted).encode()
        manifest.write_bytes(promoted_raw)
        promoted_digest = sha256(promoted_raw).hexdigest()
        promoted_lock = self.attestation(route, overrides={"manifest_sha256": promoted_digest,
                                                          "bundle_bytes": promoted["payload_bytes"] + len(promoted_raw)})
        with self.assertRaisesRegex(ValueError, "cannot enter research or Expert"):
            self.store.ingest(source, promoted_digest, *promoted_lock)
        changed = manifest_raw + b" "
        manifest.write_bytes(changed)
        digest = sha256(changed).hexdigest()
        resealed = self.attestation(route, overrides={"manifest_sha256": digest, "bundle_bytes": 4013})
        with self.assertRaisesRegex(Conflict, "seal mismatch"):
            self.store.ingest(source, digest, *resealed)
        self.assertEqual(self.store.batch(BATCH)["received_attempts"], 1)

    def test_batch_budget_and_symlink_guard(self):
        self.ingest(27529)
        with patch("phase6_native_infra.PILOT_BUDGET", 4012):
            with self.assertRaisesRegex(ValueError, "cumulative native Pilot"):
                self.ingest(25975)
        alternate = self.incoming / "symlink"
        alternate.symlink_to(self.original(25975), target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            self.store.ingest(alternate, BUNDLES[25975][2], *self.attestation(25975))
        self.assertEqual(self.store.batch(BATCH)["batch_state"], "partial_receipt")

    def test_authenticated_read_only_view_and_expert_separation(self):
        for route in BUNDLES:
            self.ingest(route)
        expert = self.root / "expert-verification"
        expert.mkdir()
        creds = {"username": "infra-test", "password_hash": generate_password_hash("test"), "secret_key": "test"}
        with self.assertRaisesRegex(ValueError, "separate verification"):
            create_app(expert, "infra-test", creds, pilot_native_infra_root=self.store.root)
        app = create_app(expert, "infra-test", creds, "verification", pilot_native_infra_root=self.store.root)
        client = app.test_client()
        base = "https://test.example"
        batch_url = f"/api/pilot/batches/{BATCH}"
        self.assertEqual(client.get(batch_url, base_url=base).status_code, 401)
        for run, attempt, seal in BUNDLES.values():
            self.assertEqual(client.get(f"/api/pilot/{run}/{attempt}/{seal}/artifacts/outcome.json",
                                        base_url=base).status_code, 401)
        self.assertEqual(client.post("/api/login", base_url=base, json={"username": "infra-test", "password": "test"}).status_code, 200)
        batch_response = client.get(batch_url, base_url=base)
        self.assertEqual(batch_response.status_code, 200)
        self.assertIn("no-store", batch_response.headers["Cache-Control"])
        report = batch_response.get_json()
        self.assertFalse(report["public_result_eligible"] or report["statistics_eligible"] or report["expert_eligible"])
        attempt_url = report["attempts"][0]["url"]
        self.assertEqual(client.get(attempt_url, base_url=base).status_code, 200)
        self.assertEqual(client.post(attempt_url, base_url=base, json={}).status_code, 405)
        self.assertEqual(client.get(attempt_url + "/frames/200", base_url=base).status_code, 404)
        for missing in ("official/checkpoint_endpoint.json", "phase6/observations.jsonl", "phase6-evidence/reference.mkv",
                        "producer-lock.json", "../data-receipt.json"):
            self.assertEqual(client.get(f"{attempt_url}/artifacts/{missing}", base_url=base).status_code, 404)
        with client.get(attempt_url + "/artifacts/manifest.json", base_url=base) as response:
            self.assertEqual(response.data, (self.original(27529) / "manifest.json").read_bytes())
        self.assertEqual(client.get("/api/collections", base_url=base).get_json()["collections"], [])
        self.assertEqual(client.get(f"/api/collection/{BUNDLES[27529][0]}", base_url=base).status_code, 400)
        self.assertEqual(client.post("/api/versions/current", base_url=base, json={}).status_code, 403)
        with self.assertRaisesRegex(ValueError, "non-evaluation record"):
            normalize_encounters(report["attempts"], source_role="sim_evaluation")
