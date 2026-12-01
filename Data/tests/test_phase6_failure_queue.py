"""Test Failure Queue grouping, scoped replay links and existing review revisions."""

from copy import deepcopy
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_evaluation_overview import OFFICIAL, sealed_json
from phase6_failure_queue import FILTERS, OFFICIAL_EVENTS, SIGNALS, official_signal_matches, partial_official_event, warning_groups
from phase6_ingest import EvaluationStore, TRANSFER_ROOT, WAVE4_ROOT
from phase6_live import verified_artifact
from phase6_native_capture import CAPTURE_ROOT, DEV10_STORE, NativeCaptureStore
from phase6_native_diagnostics import EVENT, KNOWN
from phase6_review import HumanReviewStore, event_context
from phase6_sim_export_check import rows as journal_rows
from test_phase6_evaluation_catalog import SCOPES

COLLISION = "off:criterion:1/event:1"
CANDIDATE = "candidate:9:2000000"
CPU_CASES = CAPTURE_ROOT / "cpu"
PARTIAL_RUN = "23910a58d32351e99ed2b8509e4c1cfd"
PARTIAL_ATTEMPT = "000001-cf3cbb7ada6045bb813f9f843c6d9362"
PARTIAL_SEAL = "16e59e2baa5202b7a676d2cdabb0644d387d9da41106831d336155e8e32d75ba"
PARTIAL_EVENT = "off:criterion:3/event:8"


class WarningGroupTests(unittest.TestCase):
    def test_official_signal_with_unknown_actor_requires_exact_event_source_and_clock(self):
        clock = {"occurred_world_frame": 35, "occurred_simulation_time_us": 1750000, "occurred_route_time_us": 1250000}
        official = {**clock, "event_id": "off:unit", "event_type": "YIELD_TO_EMERGENCY_VEHICLE",
                    "original_event_key": "raw:unit", "criterion": "YieldToEmergencyVehicleTest",
                    "payload": {"message": "failed to yield"}, "native_event_id": None, "actor_id": None}
        source = {**clock, "kind": "bench2drive_traffic_event", "original_event_key": "raw:unit",
                  "criterion": "YieldToEmergencyVehicleTest", "message": "failed to yield", "native_event_id": None}
        signal = {"level": "A", "actor_id": None, "event_id": "off:unit", "event_type": official["event_type"], "source": source}
        self.assertTrue(official_signal_matches(official, signal))
        self.assertEqual(list(warning_groups("off:unit", official, [(1, signal)])),
                         [("official", None, None, official, [(1, signal)])])
        for change in ({"original_event_key": "raw:other"}, {"occurred_world_frame": 36}, {"message": "another message"}):
            self.assertFalse(official_signal_matches(official, {**signal, "source": {**source, **change}}))
        self.assertFalse(official_signal_matches(official, {**signal, "actor_id": 42}))

    def test_source_identity_lifecycle_actor_and_separate_events(self):
        official = {"actor_id": 42, "original_event_key": "key"}
        prefix = {"event_id": "ev", "actor_id": 9, "level": "B"}
        rows = [
            (1, {**prefix, "warning_id": "w1", "phase": "candidate"}),
            (2, {**prefix, "warning_id": "w2", "phase": "detected"}),
            (3, {**prefix, "actor_id": 18, "warning_id": "w3"}),
            (4, {**prefix, "actor_id": None, "warning_id": "w4"}),
            (5, {**prefix, "actor_id": None, "warning_id": "w5"}),
            (6, {**prefix, "actor_id": 42, "level": "A", "source": {"original_event_key": "key"}}),
            (7, {**prefix, "actor_id": 42, "level": "A", "source": {"original_event_key": "another-key"}}),
            (8, {**prefix, "actor_id": 42, "level": "A", "source": {"original_event_key": "unbound-key"}}),
        ]
        groups = list(warning_groups("ev", official, rows))
        self.assertEqual([(kind, actor, part, [index for index, _ in records]) for kind, actor, part, _, records in groups],
                         [("official", 42, None, [6]), ("warning", 9, None, [1, 2]), ("warning", 18, None, [3]),
                          ("warning", None, 4, [4]), ("warning", None, 5, [5]), ("warning", 42, 7, [7]), ("warning", 42, 8, [8])])
        other = list(warning_groups("other", None, [(8, {**prefix, "event_id": "other"})]))
        self.assertEqual(other[0][4][0][1]["event_id"], "other")
        with self.assertRaisesRegex(ValueError, "sealed event"):
            list(warning_groups("other", None, rows))


@unittest.skipUnless(all(os.environ.get(key) for key in SCOPES), "requires the isolated Dashboard sources")
class QueueIntegrationTests(unittest.TestCase):
    def app(self, capture=None, synthetic=None):
        default_synthetic, default_capture, infra = (Path(os.environ[key]) for key in SCOPES)
        tmp = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="failure-queue-")
        self.addCleanup(tmp.cleanup)
        self.origin = "https://failure-queue.test"
        app = create_app(Path(tmp.name), "fixture", {
            "username": "queue-fixture", "password_hash": generate_password_hash("fixture"), "secret_key": "fixture-only",
        }, "verification", evaluation_root=synthetic or default_synthetic, pilot_native_capture_root=capture or default_capture,
            pilot_native_infra_root=infra)
        client = app.test_client()
        response = client.post("/api/login", base_url=self.origin, json={"username": "queue-fixture", "password": "fixture"})
        self.assertEqual(response.status_code, 200)
        return app, client

    def get(self, client, route, **kwargs):
        return client.get(route, base_url=self.origin, **kwargs)

    @staticmethod
    def replay_url(item):
        return "/api/failure-queue/replay?" + urlsplit(item["replay_url"]).query

    def test_real_infra_stays_in_overview_and_native_warnings_are_grouped(self):
        app, client = self.app()
        self.assertEqual(self.get(app.test_client(), "/api/failure-queue").status_code, 401)
        page = self.get(client, "/api/failure-queue").get_json()
        self.assertEqual(page["infrastructure_attempts"], 2)
        self.assertEqual(set(FILTERS), set(page["facets"]))
        self.assertNotIn("carla_evaluation", page["facets"]["source_kind"])
        self.assertIn("unconfirmed", page["facets"]["severity"])
        native = [item for item in page["groups"] if item["source_kind"] == "cpu_contract_fixture"]
        self.assertEqual([(item["event_id"], item["actor_id"]) for item in native], [(CANDIDATE, 9), (COLLISION, 42)])
        risk, off = native
        self.assertEqual([row["phase"] for row in risk["warning_rows"]], ["candidate", "detected", "ended"])
        self.assertEqual(len({row["journal_index_row"] for row in risk["warning_rows"]}), 3)
        self.assertEqual((risk["start"]["world_frame"], risk["end"]["world_frame"]), (200, 209))
        self.assertEqual(risk["scenario_basis"], "linked_exposure_journal")
        self.assertEqual(risk["diagnostic_warning"], "present")
        self.assertTrue(any(row["name"] == "ttc" and row["value"] == 0.5 for row in risk["metrics"]))
        self.assertEqual(off["official_failure"], "fixture_recorded")
        self.assertEqual(len(off["warning_rows"]), 1)
        self.assertEqual(off["evidence"]["status"], "partial")
        missing = next(row for row in page["groups"] if row["event_id"] == "off:fixture_missing_evidence")
        self.assertIsNone(missing["occurred"])
        self.assertEqual(missing["anchor"]["world_frame"], 13)
        self.assertEqual(missing["evidence"]["status"], "insufficient")
        overview = self.get(client, "/api/evaluation-catalog/overview").get_json()["batches"][0]
        self.assertEqual(overview["counts"]["errors"], 2)
        self.assertEqual(overview["counts"]["valid"], 0)
        route_page = self.get(client, overview["routes_url"]).get_json()
        self.assertEqual([item["attempt"]["state"] for item in route_page["entries"]], ["infrastructure_error"] * 2)

        # Facets compose before pagination and leave other sources distinguishable.
        lookup = self.get(client, "/api/failure-queue", query_string={
            "run": risk["evaluation_run_id"], "model": risk["model"], "route": "27529", "town": "Town04",
            "scenario": risk["scenario"], "official_failure": "unlinked", "diagnostic_warning": "present",
            "failure_type": "risk_warning", "candidate_cause": "unconfirmed", "severity": "unconfirmed",
            "evidence_status": "partial", "review_status": "unconfirmed",
        }).get_json()
        self.assertEqual([row["replay_url"] for row in lookup["groups"]], [risk["replay_url"]])
        self.assertEqual(self.get(client, "/api/failure-queue?offset=1&limit=1").get_json()["groups"][0]["event_id"], COLLISION)
        for bad in ("unsafe=1", "run=a&run=b", "limit=101", "severity="):
            self.assertEqual(self.get(client, "/api/failure-queue?" + bad).status_code, 400)

    def test_queue_replay_requires_exact_scope_event_actor_and_frame(self):
        app, client = self.app()
        rows = self.get(client, "/api/failure-queue").get_json()["groups"]
        for item in rows:
            replay = self.replay_url(item)
            self.assertEqual(self.get(app.test_client(), replay).status_code, 401)
            opened = self.get(client, replay)
            self.assertEqual(opened.status_code, 200)
            self.assertEqual(opened.get_json()["anchor"], item["anchor"])
            for key, value, code in (("frame", "12" if item["anchor"]["world_frame"] != 12 else "13", 404),
                                     ("event", "off:no-such-event", 404), ("actor", "666", 404),
                                     ("sha", "0" * 64, 409), ("attempt", "other-attempt", 404)):
                args = {name: vals[0] for name, vals in parse_qs(urlsplit(item["replay_url"]).query).items()}
                args[key] = value
                self.assertEqual(self.get(client, "/api/failure-queue/replay?" + urlencode(args)).status_code, code)
            native = item["source_kind"] == "cpu_contract_fixture"
            base = "/api/{}/{}/{}/{}".format("pilot" if native else "evaluation", item["evaluation_run_id"],
                                             item["attempt_id"], item["manifest_sha256"])
            frame = self.get(client, base + f"/frames/{item['anchor']['world_frame']}").get_json()
            self.assertEqual(frame["observation"]["simulation_time_us"], item["anchor"]["simulation_time_us"])
        versions = self.get(client, "/api/versions").get_json()
        self.assertEqual(client.post("/api/failure-queue", base_url=self.origin, json={}).status_code, 405)
        self.assertEqual(self.get(client, "/api/versions").get_json(), versions)

    def test_existing_synthetic_review_revision_is_read_without_enabling_writes(self):
        root = TemporaryDirectory(dir=WAVE4_ROOT, prefix="failure-queue-revisions-")
        self.addCleanup(root.cleanup)
        source = Path(os.environ[SCOPES[0]])
        synthetic = Path(root.name) / "evaluation"
        shutil.copytree(source, synthetic)
        store = EvaluationStore(synthetic)
        run = "w4-synthetic-review"
        attempt = "w4-fixture-attempt"
        bundle = store.read(run, attempt)
        reviews = HumanReviewStore(synthetic)
        context = event_context(bundle, COLLISION)
        document = {"event_id": COLLISION, "event_revision": context["event"]["revision"], "manifest_sha256": bundle.digest,
                    "judgment": "defer", "evidence": None}
        reviews.append(bundle, context, {**document, "expected_revision": 0}, "isolated-queue-fixture")
        reviews.append(bundle, context, {**document, "expected_revision": 1}, "isolated-queue-fixture")
        db = reviews.path.read_bytes()
        _, client = self.app(synthetic=synthetic)
        row, = self.get(client, "/api/failure-queue?source_kind=synthetic_producer_fixture&review_status=reviewed").get_json()["groups"]
        self.assertEqual(row["review"], {"status": "reviewed", "reason": None, "revision": 2, "judgment": "defer"})
        base = f"/api/evaluation/{run}/{attempt}/{bundle.digest}/review"
        event = self.get(client, base, query_string={"event_id": COLLISION}).get_json()
        self.assertEqual((event["review_state"], len(event["history"]), event["write_enabled"]), ("REVIEWED", 2, False))
        self.assertEqual(client.post(base, base_url=self.origin, json=document).status_code, 405)
        self.assertEqual(reviews.path.read_bytes(), db)

    @unittest.skipUnless(all((CPU_CASES / f"diagnostic-{name}").is_dir() for name in KNOWN), "requires three received CPU examples")
    def test_three_diagnostic_seals_are_kept_separate(self):
        for name, (digest, _, report) in KNOWN.items():
            with self.subTest(case=name):
                _, client = self.app(capture=CPU_CASES / f"diagnostic-{name}")
                row, = self.get(client, "/api/failure-queue?source_kind=cpu_contract_fixture").get_json()["groups"]
                self.assertEqual((row["event_id"], row["manifest_sha256"], row["diagnosis_sha256"]), (EVENT, digest, report))
                self.assertEqual((row["anchor"]["world_frame"], row["occurred"]["world_frame"], row["first_seen"]["world_frame"]), (102, 103, 105))
                self.assertEqual(len(row["findings"]), 7)
                self.assertEqual(len(row["candidate_causes"]), 4 if name == "multiple" else 0)
                self.assertEqual(row["review"]["status"], "unconfirmed")
                other = next(value[0] for value in KNOWN.values() if value[0] != digest)
                self.assertEqual(self.get(client, self.replay_url(row).replace(digest, other)).status_code, 409)

    @unittest.skipUnless(os.environ.get("EVO_TEST_INDEPENDENT_REAL") == "1", "requires the isolated official Dev10 copy")
    def test_partial_official_collision_is_confirmed_without_promoting_attempt_audit(self):
        app, client = self.app(capture=DEV10_STORE)
        for route, event, frame, actor_id, failure_type in (
            (17569, PARTIAL_EVENT, 16161, 28681, "COLLISION_VEHICLE"),
            (25378, "off:criterion:9/event:19", 11034, None, "YIELD_TO_EMERGENCY_VEHICLE"),
        ):
            with self.subTest(route=route):
                route_url = f"/api/failure-queue?route={route}&source_kind=carla_evaluation"
                unfiltered = self.get(client, route_url).get_json()
                confirmed = self.get(client, route_url + "&official_failure=confirmed").get_json()
                self.assertEqual(confirmed["total"], 1)
                self.assertEqual(confirmed["groups"], unfiltered["groups"])
                row, = confirmed["groups"]
                self.assertEqual((row["event_id"], row["anchor"]["world_frame"], row["actor_id"], row["failure_type"]),
                                 (event, frame, actor_id, failure_type))
                self.assertEqual(row["event_revision"], 1)
                self.assertEqual((row["official_failure"], row["evidence"]["status"]), ("confirmed", "partial"))
                replay = self.replay_url(row)
                self.assertEqual(self.get(app.test_client(), replay).status_code, 401)
                self.assertEqual(self.get(client, replay).get_json()["anchor"], row["anchor"])
                if route == 17569:
                    self.assertEqual((row["evaluation_run_id"], row["attempt_id"], row["manifest_sha256"]),
                                     (PARTIAL_RUN, PARTIAL_ATTEMPT, PARTIAL_SEAL))
                    self.assertEqual(self.get(client, replay.replace(PARTIAL_SEAL, "0" * 64)).status_code, 409)
        _, receipt, _ = NativeCaptureStore(DEV10_STORE).read(PARTIAL_RUN, PARTIAL_ATTEMPT, PARTIAL_SEAL)
        self.assertEqual(receipt["telemetry"]["state"], "partial")
        self.assertEqual(receipt["telemetry"]["official_event_audit"],
                         {"state": "unavailable", "reason": "official_record_or_telemetry_incomplete"})

    @unittest.skipUnless(os.environ.get("EVO_TEST_INDEPENDENT_REAL") == "1", "requires the isolated official Dev10 copy")
    def test_partial_confirmation_rejects_conflicting_or_unbound_evidence(self):
        seal, receipt, folder = NativeCaptureStore(DEV10_STORE).read(PARTIAL_RUN, PARTIAL_ATTEMPT, PARTIAL_SEAL)
        documents = {name: sealed_json(seal, receipt, folder, name) for name in ("run.json", "attempt.json", "outcome.json", OFFICIAL)}
        events = list(journal_rows(verified_artifact(folder, receipt, OFFICIAL_EVENTS)))
        signals = list(journal_rows(verified_artifact(folder, receipt, SIGNALS)))
        official, = [event for event in events if event["event_id"] == PARTIAL_EVENT]
        signal, = [signal for signal in signals if signal["event_id"] == PARTIAL_EVENT]

        def confirm(**overrides):
            args = {"receipt": receipt, "run": documents["run.json"], "outcome": documents["outcome.json"],
                    "official": official, "warnings": [(1, signal)]}
            files = {"attempt.json": documents["attempt.json"], OFFICIAL: documents[OFFICIAL],
                     OFFICIAL_EVENTS: events, SIGNALS: signals}
            for key, value in overrides.items():
                (args if key in args else files)[key] = value
            with patch("phase6_failure_queue.sealed_json", side_effect=lambda seal, receipt, folder, name: files[name]), \
                 patch("phase6_failure_queue.rows", side_effect=lambda path: iter(files[path.relative_to(folder).as_posix()])):
                return partial_official_event(seal, folder=folder, **args)

        self.assertTrue(confirm())
        for changes in (
            {"actor_id": 42}, {"event_type": "COLLISION_STATIC"}, {"level": "B"}, {"phase": "ended"},
            {"source": {**signal["source"], "original_event_key": "criterion:3/event:88"}},
            {"source": {**signal["source"], "native_event_id": "another-native-id"}},
            {"source": {**signal["source"], "occurred_world_frame": 16163}},
            {"source": {**signal["source"], "world_frame": 16164}},
            {"source": {**signal["source"], "message": official["payload"]["message"][:24]}},
        ):
            with self.subTest(signal=changes):
                self.assertFalse(confirm(warnings=[(1, {**signal, **changes})]))

        for field, change in (("evaluation_run_id", "other-run"), ("attempt_id", "other-attempt"), ("route_id", 25378)):
            with self.subTest(event_scope=field):
                self.assertFalse(confirm(official={**official, field: change}))
        for receipt_change in ({"source_kind": "cpu_contract_fixture"}, {"source_kind": "synthetic_producer_fixture"},
                               {"evaluation_cohort": "technical_capture"},
                               {"statistics": {"official_route_result_eligible": False}}):
            with self.subTest(receipt=receipt_change):
                self.assertFalse(confirm(receipt={**receipt, **receipt_change}))

        event_id = "off:criterion:3/event:99"
        duplicate_message = {**official, "event_id": event_id, "original_event_key": "criterion:3/event:99"}
        duplicate_key = {**official, "event_id": event_id, "payload": {"message": "another collision"}}
        conflicting_revision = {**official, "revision": 2, "actor_id": 42}
        for extra in (duplicate_message, duplicate_key, conflicting_revision):
            with self.subTest(journal=extra["event_id"], revision=extra["revision"]):
                self.assertFalse(confirm(**{OFFICIAL_EVENTS: [*events, extra]}))
        self.assertFalse(confirm(**{OFFICIAL_EVENTS: [row for row in events if row != official]}))
        self.assertFalse(confirm(**{SIGNALS: [*signals, signal]}))
        self.assertFalse(confirm(**{SIGNALS: []}))
        self.assertFalse(confirm(warnings=[]))

        message = official["payload"]["message"]
        for labels in ({"collisions_vehicle": [message[:24]]}, {"collisions_layout": [message]},
                       {"collisions_vehicle": [message, message]}):
            bad_outcome = deepcopy(documents["outcome.json"])
            bad_outcome["official_record"]["infractions"] = labels
            self.assertFalse(confirm(outcome=bad_outcome))
        self.assertFalse(confirm(**{"attempt.json": {**documents["attempt.json"], "attempt_id": "other-attempt"}}))
        self.assertFalse(confirm(**{OFFICIAL: {**documents[OFFICIAL], "eligible": False}}))
        self.assertFalse(confirm(**{OFFICIAL: {**documents[OFFICIAL], "_checkpoint": {"records": [], "progress": [1, 1]}}}))
