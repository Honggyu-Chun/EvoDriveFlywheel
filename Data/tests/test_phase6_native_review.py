"""Native diagnosis writes are revisioned, technical-only in tests, and separate from blind review."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_independent_reference import REFERENCE_ROOT, ReferenceLedger, project
from phase6_ingest import TRANSFER_ROOT
from phase6_native_capture import DEV10_STORE, NativeCaptureStore
from phase6_native_diagnostics import ACTUAL_REPORTS
from phase6_native_review import JUDGMENTS, REVIEW_ROOT, NativeDiagnosisLedger, completion_basis, review_history
from phase6_reference_media import reference_media


USERNAME = "native-diagnosis-test"
PASSWORD = uuid4().hex
CREDS = {"username": USERNAME, "password_hash": generate_password_hash(PASSWORD), "secret_key": uuid4().hex}
ORIGIN = "https://localhost"


def client_for(app):
    client = app.test_client()
    assert post(client, "/api/login", {"username": USERNAME, "password": PASSWORD}).status_code == 200
    return client


def get(client, path):
    return client.get(path, base_url=ORIGIN)


def post(client, path, payload):
    return client.post(path, json=payload, base_url=ORIGIN)


def decision(context, **changes):
    fields = ("run", "attempt", "manifest_sha256", "event_id", "event_revision", "diagnosis_sha256", "rule_set_version")
    binding = {"independent_completion": context["independent_completion"]} if "independent_completion" in context else {}
    return {**{key: context[key] for key in fields}, **binding, "judgment": "defer", "expected_revision": 0,
            "operation_id": uuid4().hex, "candidate_causes": [], "reason": "", "note": "",
            "evidence": None, **changes}


def completed_reference(key, revision=1, **changes):
    reviewer, run, attempt, seal = key
    completion = {"result": "no_observations", "coverage": [{"start": {"pts_us": 250_000}, "end": {"pts_us": 500_000}}],
                  "video_state": "preserved_partial"}
    past = [{"action": action, "completion": completion} for action in ["complete", "reopen"] * ((revision - 1) // 2)]
    latest = {"action": "complete", "revision": revision, "reviewer": reviewer, "evaluation_run_id": run,
              "attempt_id": attempt, "manifest_sha256": seal, "completion": completion,
              "media_sha256": "a" * 64, "operation_id": f"{revision:032x}", "record_scope": "researcher_reference", **changes}
    return project([*past, latest])


def official_state():
    files = sorted(DEV10_STORE.glob("sealed/*/*/data-capture-receipt.json")) + sorted(
        DEV10_STORE.glob("sealed/*/*/bundle/manifest.json"))
    return {path: sha256(path.read_bytes()).hexdigest() for path in files}


@unittest.skipUnless(os.environ.get("EVO_TEST_INDEPENDENT_REAL") == "1", "requires the verified official Dev10 copy")
class NativeDiagnosisReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (REVIEW_ROOT / "technical").mkdir(mode=0o700, parents=True, exist_ok=True)
        cls.store = NativeCaptureStore(DEV10_STORE)
        cls.targets = {row["route_id"]: row for row in cls.store.listing(0, 20)["attempts"]
                       if row["manifest_sha256"] in ACTUAL_REPORTS}
        assert set(cls.targets) == {17569, 25378}
        cls.unchanged = official_state()
        assert len(cls.unchanged) == 20
        cls.independent = REFERENCE_ROOT / "research/human-reference.sqlite3"
        cls.research = REVIEW_ROOT / "research/researcher-diagnosis.sqlite3"
        assert not cls.independent.exists() and not cls.research.exists()

    @classmethod
    def tearDownClass(cls):
        assert official_state() == cls.unchanged
        assert not cls.independent.exists() and not cls.research.exists()

    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=REVIEW_ROOT / "technical")
        self.addCleanup(area.cleanup)
        self.work = Path(area.name)
        self.ledger = self.work / "technical-diagnosis.sqlite3"

    def app(self, **kwargs):
        return create_app(self.work / "expert", USERNAME, CREDS, "verification",
                          pilot_native_capture_root=DEV10_STORE, **kwargs)

    def technical(self):
        return self.app(native_diagnosis_review_root=self.work, native_diagnosis_review_test=True)

    def case(self, route):
        target = self.targets[route]
        event = ACTUAL_REPORTS[target["manifest_sha256"]][1]
        prefix = "/api/pilot/" + "/".join(target[key] for key in ("evaluation_run_id", "attempt_id", "manifest_sha256"))
        return prefix, event

    def context(self, client, route):
        prefix, event = self.case(route)
        response = get(client, f"{prefix}/diagnosis?event={event}")
        self.assertEqual(response.status_code, 200)
        diagnosis = response.json
        self.assertEqual(diagnosis["state"], "available")
        url = diagnosis["review_url"]
        review = get(client, url)
        self.assertEqual(review.status_code, 200)
        return diagnosis, url, review.json

    def test_default_native_pinned_reports_stay_read_only(self):
        client = client_for(self.app())
        for route in self.targets:
            with self.subTest(route=route):
                prefix, event = self.case(route)
                read = get(client, f"{prefix}/diagnosis?event={event}").json
                _, _, frame, digest = ACTUAL_REPORTS[read["manifest_sha256"]]
                self.assertEqual((read["diagnosis_sha256"], read["document"]["requested_world_frame"]), (digest, frame))
                self.assertIsNone(read["review_url"])
                self.assertEqual(post(client, f"{prefix}/diagnosis/review?event={event}&sha={digest}", {}).status_code, 403)
                self.assertEqual(get(client, read["anchors"][str(frame)]["url"]).json["world_frame"], frame)
                self.assertEqual(get(client, read["sources"]["diagnosis"]).headers["ETag"], f'"{digest}"')
                self.assertEqual(get(client, f"{prefix}/diagnosis?event=unknown").status_code, 404)
        self.assertFalse(self.ledger.exists())

    def test_technical_append_retry_stale_and_audit_on_real_seals(self):
        app = self.technical()
        client = client_for(app)
        for route in self.targets:
            with self.subTest(route=route):
                diagnosis, url, context = self.context(client, route)
                self.assertEqual(get(app.test_client(), url).status_code, 401)
                self.assertEqual(post(app.test_client(), url, {}).status_code, 401)
                self.assertEqual(set(context["judgments"]), set(JUDGMENTS))
                self.assertNotIn("independent_completion", context)
                self.assertEqual(post(client, url, decision(context, independent_completion={"revision": 1,
                                                                                            "evidence_sha256": "a"*64})).status_code, 400)
                frame = diagnosis["document"]["requested_world_frame"]
                evidence = next(row for row in context["evidence_frames"] if row["world_frame"] == frame)
                first = decision(context, judgment="insufficient_evidence", reason="Technical test", evidence=evidence)
                result = post(client, url, first)
                self.assertEqual(result.status_code, 201)
                entry = result.json["entry"]
                self.assertEqual(entry["review_revision"], 1)
                self.assertEqual(entry["reviewer"], USERNAME)
                self.assertTrue(entry["reviewed_at_utc"].endswith("+00:00"))
                self.assertEqual(entry["record_scope"], "native_diagnosis_technical")
                self.assertNotIn("independent_completion", entry)
                self.assertNotIn("independent_completion_status", entry)
                self.assertFalse(entry["official_statistics_eligible"] or entry["expert_eligible"])
                self.assertEqual(len(entry["rule_versions"]), 7)
                retry = post(client, url, first)
                self.assertEqual((retry.status_code, retry.json["entry"]), (200, entry))
                self.assertEqual(post(client, url, first | {"note": "changed operation"}).status_code, 409)
                self.assertEqual(post(client, url, decision(context)).status_code, 409)
                edited = post(client, url, decision(context, expected_revision=1, note="Revision two"))
                self.assertEqual(edited.status_code, 201)
                self.assertEqual(edited.json["entry"]["previous_revision"], 1)
                self.assertEqual(edited.json["entry"]["changes"]["judgment"]["previous"], "insufficient_evidence")
                self.assertEqual([row["review_revision"] for row in get(client, url).json["history"]], [1, 2])
                self.assertEqual(get(client, "/api/evaluation-statistics").status_code, 404)
                self.assertEqual(get(client, "/api/versions").status_code, 404)
                self.assertEqual(get(client, "/api/independent-reference").status_code, 404)
        with sqlite3.connect(self.ledger) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                db.execute("DELETE FROM native_diagnosis_log")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                db.execute("UPDATE native_diagnosis_log SET entry='{}'")

    def test_wrong_diagnosis_version_event_seal_frame_and_cause_fail_closed(self):
        client = client_for(self.technical())
        diagnosis, url, context = self.context(client, 25378)
        _, _, other = self.context(client, 17569)
        for change in ({"run": other["run"]}, {"attempt": other["attempt"]}, {"event_id": other["event_id"]},
                       {"event_revision": context["event_revision"] + 1}, {"manifest_sha256": "0"*64},
                       {"diagnosis_sha256": other["diagnosis_sha256"]}, {"rule_set_version": "unverified"}):
            with self.subTest(change=change):
                self.assertEqual(post(client, url, decision(context, **change)).status_code, 409)
        self.assertEqual(post(client, url.replace(diagnosis["diagnosis_sha256"], "0"*64), decision(context)).status_code, 409)
        self.assertEqual(post(client, url, decision(context, judgment="false_positive", evidence=other["evidence_frames"][0])).status_code, 400)
        self.assertEqual(post(client, url, decision(context, judgment="insufficient_evidence")).status_code, 400)
        self.assertEqual(post(client, url, decision(context, judgment="add_cause")).status_code, 400)
        self.assertEqual(get(client, url).json["history"], [])

    def test_concurrent_writers_advance_one_revision(self):
        app = self.technical()
        _, url, context = self.context(client_for(app), 17569)

        def send(index):
            return post(client_for(app), url, decision(context, note=str(index))).status_code

        with ThreadPoolExecutor(2) as workers:
            self.assertEqual(sorted(workers.map(send, (1, 2))), [201, 409])
        self.assertEqual(len(get(client_for(app), url).json["history"]), 1)

    def test_approved_same_account_requires_current_independent_completion(self):
        research_root = REVIEW_ROOT / "research"
        research_root.mkdir(mode=0o700, exist_ok=True)
        with self.assertRaisesRegex(ValueError, "approved authenticated reviewer"):
            self.app(native_diagnosis_review_root=research_root, native_diagnosis_approved_reviewer="another-reviewer")
        with self.assertRaisesRegex(ValueError, "research reviewer"):
            self.app(native_diagnosis_review_root=self.work, native_diagnosis_review_test=True,
                     native_diagnosis_approved_reviewer=USERNAME)
        with self.assertRaisesRegex(ValueError, "연구·기술 구획"):
            NativeDiagnosisLedger(self.work, technical=False)
        app = self.app(native_diagnosis_review_root=research_root, native_diagnosis_approved_reviewer=USERNAME)
        client = client_for(app)
        prefix, event = self.case(25378)
        capture = self.targets[25378]
        key = (USERNAME, capture["evaluation_run_id"], capture["attempt_id"], capture["manifest_sha256"])
        diagnosis_path = f"{prefix}/diagnosis?event={event}"
        self.assertEqual(get(client, diagnosis_path).status_code, 403)

        def completed(_ledger, scope):
            return completed_reference(key) if scope == key else project([])

        with patch.object(ReferenceLedger, "read", autospec=True, side_effect=completed):
            _, url, context = self.context(client, 25378)
            self.assertEqual(context["record_scope"], "native_diagnosis_researcher")
            self.assertEqual(get(client, f"{self.case(17569)[0]}/diagnosis?event={self.case(17569)[1]}").status_code, 403)
            self.assertEqual(get(client, f"{prefix}/comparison").status_code, 404)
            self.assertEqual(get(client, "/api/evaluation-catalog").status_code, 404)
        self.assertEqual(post(client, url, decision(context)).status_code, 403)

        blind = client_for(self.app(independent_reference_root=REFERENCE_ROOT/"research", independent_reference_read_only=True))
        self.assertEqual(get(blind, "/api/independent-reference").status_code, 200)
        self.assertEqual(get(blind, diagnosis_path).status_code, 404)
        self.assertEqual(get(blind, "/api/evaluation-statistics").status_code, 404)

    def test_research_submission_is_bound_to_current_completion_and_preserves_prior_entries(self):
        root = REVIEW_ROOT / "research"
        root.mkdir(mode=0o700, exist_ok=True)
        client = client_for(self.app(native_diagnosis_review_root=root, native_diagnosis_approved_reviewer=USERNAME))
        capture = self.targets[25378]
        key = (USERNAME, capture["evaluation_run_id"], capture["attempt_id"], capture["manifest_sha256"])
        reference = completed_reference(key)
        fixture = NativeDiagnosisLedger(self.work, technical=True)
        fixture.scope = "native_diagnosis_researcher"  # Apply research validation to the temporary SQL file only.
        connect = NativeDiagnosisLedger.connect
        with patch.object(ReferenceLedger, "read", autospec=True, side_effect=lambda _, scope: reference if scope == key else project([])), \
             patch.object(NativeDiagnosisLedger, "connect", autospec=True, side_effect=lambda _, **options: connect(fixture, **options)):
            _, url, first = self.context(client, 25378)
            basis = first["independent_completion"]
            self.assertEqual(set(basis), {"revision", "evidence_sha256"})
            self.assertEqual(basis["revision"], 1)
            self.assertEqual(get(client, url).json["independent_completion"], basis)
            payload = decision(first)
            no_basis = {field: value for field, value in payload.items() if field != "independent_completion"}
            for submitted in (no_basis, payload | {"independent_completion": basis | {"revision": True}},
                              payload | {"independent_completion": basis | {"evidence_sha256": "b" * 64}},
                              payload | {"independent_completion": completion_basis(
                                  (USERNAME, "other-run", key[2], key[3]),
                                  completed_reference((USERNAME, "other-run", key[2], key[3]))) }):
                self.assertEqual(post(client, url, submitted).status_code, 409)
            self.assertFalse(fixture.path.exists())
            created = post(client, url, payload)
            self.assertEqual(created.status_code, 201)
            original = created.json["entry"]
            self.assertEqual(original["independent_completion"], basis)
            retry = post(client, url, payload)
            self.assertEqual((retry.status_code, retry.json["entry"]), (200, original))
            self.assertEqual(get(client, url).json["history"][0]["independent_completion_status"], "current")
            reference = project([*reference["history"], {"action": "reopen"}])
            self.assertEqual(get(client, url).status_code, 403)
            self.assertEqual(post(client, url, payload).status_code, 403)

            reference = completed_reference(key, 3)
            self.assertEqual(post(client, url, payload).status_code, 409)
            before = fixture.path.read_bytes()
            refreshed = get(client, url).json
            self.assertEqual(refreshed["independent_completion"]["revision"], 3)
            self.assertNotEqual(refreshed["independent_completion"]["evidence_sha256"], basis["evidence_sha256"])
            self.assertEqual(refreshed["history"], [original | {"independent_completion_status": "previous"}])
            self.assertEqual(fixture.path.read_bytes(), before)
            self.assertEqual(post(client, url, decision(refreshed, expected_revision=1)).status_code, 201)
            history = get(client, url).json["history"]
            self.assertEqual([item["independent_completion_status"] for item in history], ["previous", "current"])
            legacy = {field: value for field, value in deepcopy(original).items() if field != "independent_completion"}
            self.assertEqual(review_history([legacy], refreshed["independent_completion"]),
                             [legacy | {"independent_completion_status": "legacy_unrecorded"}])
            self.assertNotIn("independent_completion", legacy)

    def test_shared_guard_serializes_against_independent_append_until_native_commit(self):
        root = REVIEW_ROOT / "research"
        root.mkdir(mode=0o700, exist_ok=True)
        tech = REFERENCE_ROOT / "technical"
        tech.mkdir(mode=0o700, exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=tech, prefix="native-reference-guard-")
        self.addCleanup(scratch.cleanup)
        independent = ReferenceLedger(Path(scratch.name), technical=True)
        with patch("phase6_native_review.ReferenceLedger", return_value=independent):
            app = self.app(native_diagnosis_review_root=root, native_diagnosis_approved_reviewer=USERNAME)
        client = client_for(app)
        capture = self.targets[25378]
        key = (USERNAME, capture["evaluation_run_id"], capture["attempt_id"], capture["manifest_sha256"])
        scope = {name: capture[name] for name in ("evaluation_run_id", "attempt_id", "route_id", "evaluation_batch_id")}
        frame = {"world_frame": 1, "pts_us": 0, "simulation_time_us": 0, "route_time_us": 0,
                 "observation_id": "obs:1", "missing_cameras": []}
        media = reference_media(None, "c" * 64, "complete", [frame])
        change = {"action": "complete", "operation_id": uuid4().hex, "expected_revision": 0,
                  "manifest_sha256": key[-1], "media_sha256": media.sha256,
                  "result": "no_observations", "confirmed_coverage": True}
        native_started, release, writer_started, writer_done = (Event() for _ in range(4))

        def persist(_ledger, context, _body, _reviewer):
            native_started.set()
            assert release.wait(6)
            return {"independent_completion": context["independent_completion"]}, True

        def update_reference():
            writer_started.set()
            result = independent.append(key, scope, media, change)
            writer_done.set()
            return result

        with patch.object(ReferenceLedger, "read", autospec=True, return_value=completed_reference(key)), \
             patch.object(NativeDiagnosisLedger, "append", autospec=True, side_effect=persist):
            _, url, context = self.context(client, 25378)
            with ThreadPoolExecutor(2) as workers:
                native = workers.submit(post, client, url, decision(context))
                try:
                    self.assertTrue(native_started.wait(3))
                    writer = workers.submit(update_reference)
                    self.assertTrue(writer_started.wait(3))
                    self.assertFalse(writer_done.wait(.15))
                finally:
                    release.set()
                self.assertEqual(native.result(timeout=3).status_code, 201)
                self.assertTrue(writer.result(timeout=3)[1])
        self.assertEqual(independent.read(key)["revision"], 1)
        self.assertFalse(self.research.exists())

    def test_tampered_report_bytes_fail_both_read_and_append(self):
        client = client_for(self.technical())
        _, url, context = self.context(client, 25378)
        prefix, event = self.case(25378)
        path = self.work / "live-pilot" / ACTUAL_REPORTS[context["manifest_sha256"]][0]
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        with patch("phase6_native_diagnostics.TRANSFER_ROOT", self.work):
            self.assertEqual(get(client, f"{prefix}/diagnosis?event={event}").status_code, 409)
            self.assertEqual(post(client, url, decision(context)).status_code, 409)
        self.assertFalse(self.ledger.exists())


if __name__ == "__main__":
    unittest.main()
