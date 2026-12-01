"""Verify SIM CPU evidence without promoting fixtures to actual evaluation results."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlencode

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_ingest import Conflict, TRANSFER_ROOT, json_object
from phase6_native_capture import CAPTURE_ROOT, NativeCaptureStore
from phase6_native_diagnostics import (
    APPLICABLE, ARCHIVE_NAME, EVENT, FINDING_FIELDS, KNOWN, REFERENCE, SIDE, read_diagnostic, stage, validate,
)


@unittest.skipUnless((REFERENCE / ARCHIVE_NAME).is_file(), "requires the approved Manager diagnostic transfer")
class NativeDiagnosticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cpu = CAPTURE_ROOT / "cpu"
        cpu.mkdir(parents=True, exist_ok=True)
        cls.fixtures = {}
        for case_name in KNOWN:
            scratch = TemporaryDirectory(dir=cpu, prefix="diagnostic-case-")
            cls.addClassCleanup(scratch.cleanup)
            store = NativeCaptureStore(Path(scratch.name))
            staged = stage(case_name, store)
            run, attempt = staged["evaluation_run_id"], staged["attempt_id"]
            digest = staged["input_manifest_sha256"]
            scope = f"/api/pilot/{run}/{attempt}/{digest}"
            seal, _, folder = store.read(run, attempt, digest)
            cls.fixtures[case_name] = (store, seal, folder, scope)

    def login_app(self, store):
        tmp = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="diagnosis-approval-boundary-")
        self.addCleanup(tmp.cleanup)
        app = create_app(Path(tmp.name), "fixture", {
            "username": "diagnostic-test", "password_hash": generate_password_hash("fixture"), "secret_key": "cpu-only",
        }, "verification", pilot_native_capture_root=store.root)
        client = app.test_client()
        self.origin = "https://test.native.invalid"
        reply = client.post("/api/login", base_url=self.origin, json={"username": "diagnostic-test", "password": "fixture"})
        self.assertEqual(reply.status_code, 200)
        return app, client

    def diag_url(self, scope, route="", *, event=EVENT, sha=None):
        args = {"event": event}
        if sha is not None:
            args["sha"] = sha
        return scope + "/diagnosis" + route + "?" + urlencode(args)

    def test_all_three_original_pairs_and_four_verdicts(self):
        verdicts, scopes = set(), set()
        for name, (store, seal, folder, endpoint) in self.fixtures.items():
            with self.subTest(case=name):
                _, client = self.login_app(store)
                summary = client.get(endpoint, base_url=self.origin).get_json()
                scopes.add((summary["evaluation_run_id"], summary["attempt_id"], summary["route_id"]))
                for key in ("public_result_eligible", "statistics_eligible", "expert_eligible"):
                    self.assertFalse(summary[key])
                videos = client.get(endpoint + "/videos", base_url=self.origin).get_json()
                self.assertEqual(videos["total"], 0)
                self.assertEqual(sha256((folder / "manifest.json").read_bytes()).hexdigest(), KNOWN[name][0])
                response = client.get(self.diag_url(endpoint), base_url=self.origin)
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                result = response.get_json()
                self.assertEqual(result["manifest_sha256"], seal.digest)
                self.assertEqual(result["diagnosis_sha256"], KNOWN[name][2])
                doc = result["document"]
                self.assertEqual(len(doc["diagnostics"]), 7)
                self.assertTrue(all(row.keys() == FINDING_FIELDS for row in doc["diagnostics"]))
                verdicts.update(row["evidence_status"] for row in doc["diagnostics"])
                self.assertEqual(doc["statistics_exclusion"], "cpu_contract_fixture")
                self.assertEqual(set(result["anchors"]), {"101", "102", "103", "105"})
                for part, index in (("diagnosis", 2), ("case", 1)):
                    raw = client.get(result["sources"][part], base_url=self.origin)
                    self.assertEqual(sha256(raw.data).hexdigest(), KNOWN[name][index])
                rules = {row["rule_id"]: row for row in doc["diagnostics"]}
                speed = rules["speed.target_during_required_hold"]
                if name == "multiple":
                    self.assertEqual(len(doc["root_cause_candidates"]), 4)
                    self.assertEqual(speed["evidence_status"], "SUPPORTED")
                    self.assertTrue(speed["supporting_artifacts"])
                elif name == "normal-yield":
                    self.assertEqual(speed["evidence_status"], "NOT_SUPPORTED")
                    self.assertEqual(doc["context"]["required_behavior_samples"][0]["basis"], "ACTIVE_PEDESTRIAN_YIELD")
                    self.assertEqual(rules["navigation.applied_route_branch"]["evidence_status"], "NOT_APPLICABLE")
                else:
                    perception = rules["perception.visible_actor_class"]
                    self.assertEqual(perception["confidence_or_evidence_level"], "AMBIGUOUS")
                    self.assertTrue(perception["supporting_artifacts"] and perception["contradictory_evidence"])
                    self.assertEqual(doc["root_cause_candidates"], [])
        self.assertEqual(verdicts, set(APPLICABLE))
        self.assertEqual(len(scopes), 1)

    def test_scope_frame_event_path_and_sha_rejection(self):
        store, _, _, endpoint = self.fixtures["multiple"]
        app, client = self.login_app(store)
        digest = KNOWN["multiple"][2]
        total = client.get(self.diag_url(endpoint), base_url=self.origin).get_json()
        target = total["anchors"]["102"]["url"]
        self.assertEqual(app.test_client().get(target, base_url=self.origin).status_code, 401)
        self.assertEqual(app.test_client().get(self.diag_url(endpoint), base_url=self.origin).status_code, 401)
        self.assertEqual(app.test_client().get(total["sources"]["case"], base_url=self.origin).status_code, 401)
        jump = client.get(target, base_url=self.origin).get_json()
        self.assertEqual((jump["world_frame"], jump["simulation_time_us"], jump["route_time_us"]), (102, 5100000, 100000))
        detail = client.get(jump["frame_url"], base_url=self.origin).get_json()
        self.assertEqual(detail["applied_prediction_references"][0]["prediction_id"], "pred:3")
        self.assertEqual(detail["predictions"][0]["prediction_id"], "pred:5")
        bad_seal = endpoint.rsplit("/", 1)[0] + "/" + KNOWN["normal-yield"][0]
        cases = [
            (self.diag_url(bad_seal), 409), (self.diag_url(endpoint, sha=KNOWN["normal-yield"][2]), 409),
            (self.diag_url(endpoint, event="off:another-event"), 404),
            (self.diag_url(endpoint, "/frames/104", sha=digest), 404),
            (self.diag_url(endpoint, "/frames/102", sha=digest, event="off:another-event"), 404),
            (self.diag_url(endpoint, "/source/%2e%2e%2frun.json", sha=digest), 404),
            (self.diag_url(endpoint, "/source/run.json", sha=digest), 404),
            (self.diag_url(endpoint, "/source/case", sha="../elsewhere"), 400),
        ]
        for url, code in cases:
            self.assertEqual(client.get(url, base_url=self.origin).status_code, code, url)
        self.assertEqual(client.post(self.diag_url(endpoint), base_url=self.origin, json={}).status_code, 405)

    def test_reimport_is_idempotent_and_same_id_other_seal_is_rejected(self):
        store, _, _, _ = self.fixtures["multiple"]
        self.assertFalse(stage("multiple", store)["capture_created"])
        with self.assertRaises(Conflict):
            stage("normal-yield", store)

    def test_tampered_sidecar_bytes_are_rejected_without_changing_the_input(self):
        temp = TemporaryDirectory(dir=CAPTURE_ROOT / "cpu", prefix="diagnostic-tamper-")
        self.addCleanup(temp.cleanup)
        store = NativeCaptureStore(Path(temp.name))
        staged = stage("conflict", store)
        seal = staged["input_manifest_sha256"]
        source = store.root / SIDE / seal / "diagnosis.json"
        source.chmod(0o600)
        with source.open("ab") as stream:
            stream.write(b"\n")
        _, client = self.login_app(store)
        path = "/api/pilot/{evaluation_run_id}/{attempt_id}/{input_manifest_sha256}".format(**staged)
        self.assertEqual(client.get(self.diag_url(path), base_url=self.origin).status_code, 409)
        self.assertEqual(client.get(path, base_url=self.origin).get_json()["manifest_sha256"], seal)

    def test_reference_fields_cannot_cross_to_an_unbound_path_or_frame(self):
        store, seal, folder, _ = self.fixtures["multiple"]
        result = read_diagnostic(store, seal, folder)
        case = json_object(result.case_raw)
        for change, message in (({"file": "../case.json"}, "unsafe intake file path"),
                                ({"world_frame": 104}, "World Frame or clocks"),
                                ({"observation_id": "obs:104"}, "Observation ID"),
                                ({"prediction_id": "pred:11"}, "Prediction belongs to another Frame")):
            document = deepcopy(result.document)
            source = document["diagnostic_evidence"]["stages"][2]["observation"]
            source.update(change)
            with self.assertRaisesRegex(ValueError, message):
                validate(seal, folder, "multiple", case, document)
