"""Verify blind review isolation, actual media anchors and append-only revisions."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_independent_reference import (
    BURDEN_INTERACTIONS, BURDEN_SCHEMA, REFERENCE_ROOT, ReferenceLedger, observation, project,
)
from phase6_native_capture import DEV10_STORE, NativeCaptureStore
from phase6_reference_media import reference_media

ORIGIN = "https://blind.test"
TEST_API = "/api/independent-reference-test"
REAL_API = "/api/independent-reference"
TECH_ROOT = REFERENCE_ROOT / "technical"
FIXTURES = os.environ.get("EVO_TEST_INDEPENDENT_CPU")
PASSWORD = "fixture-password"


def app_for(root, capture, ledger, *, technical, username="blind-verifier", **options):
    auth = {"username": username, "password_hash": generate_password_hash(PASSWORD), "secret_key": "isolated-credential"}
    return create_app(root, "expert-owner", auth, "verification", pilot_native_capture_root=capture,
                      independent_reference_root=ledger, independent_reference_test=technical, **options)


def session(app, username="blind-verifier"):
    client = app.test_client()
    assert client.post("/api/login", base_url=ORIGIN, json={"username": username, "password": PASSWORD}).status_code == 200
    return client


def get(client, path, **kwargs):
    return client.get(path, base_url=ORIGIN, **kwargs)


def post(client, path, body):
    return client.post(path, base_url=ORIGIN, json=body)


def anchor(row):
    return {key: row[key] for key in ("pts_us", "world_frame", "observation_id")}


def draft(first, last=None, **kwargs):
    return {"start": anchor(first), "end": anchor(last or first), "evidence": anchor(first),
            "event_type": "near_miss", "actor": None, "actor_id": None, "worth_reviewing": "yes",
            "official_failure": "unconfirmed", "deferred": False, "note": "", **kwargs}


def action(item, kind, revision=0, **extra):
    return dict(action=kind, expected_revision=revision, operation_id=uuid4().hex,
                manifest_sha256=item["manifest_sha256"], media_sha256=item["media"]["sha256"], **extra)


class ReferenceConfigurationTests(unittest.TestCase):
    def test_rejects_approval_without_reference_and_with_technical_mode(self):
        auth = {"username": "allowed", "password_hash": "", "secret_key": "test-key"}
        with self.assertRaisesRegex(ValueError, "Independent reference storage is required"):
            create_app(None, "operator", auth, independent_reference_approved_reviewer="allowed")
        for explicit_read_only in (False, True):
            with self.subTest(explicit_read_only=explicit_read_only), self.assertRaisesRegex(ValueError, "Technical independent reference"):
                create_app(None, "operator", auth, "verification", pilot_native_capture_root=Path("capture"),
                           independent_reference_root=Path("technical"), independent_reference_test=True,
                           independent_reference_read_only=explicit_read_only, independent_reference_approved_reviewer="allowed")


class VisibleCoverageTests(unittest.TestCase):
    def test_gap_and_missing_cameras_are_excluded_from_claimed_intervals(self):
        def point(index, pts, missing=()):
            return {"world_frame": index, "pts_us": pts, "simulation_time_us": 1_000_000 + pts,
                    "route_time_us": 50_000 + pts, "observation_id": f"obs:{index}", "missing_cameras": list(missing)}

        first, second = point(10, 0), point(15, 250_000)
        blank = point(20, 500_000, (f"rgb_{i}" for i in range(1, 7)))
        later, after_gap = point(25, 750_000), point(35, 1_250_000, ["rgb_6"])
        media = reference_media(None, "a" * 64, "complete", [first, second, blank, later, after_gap])
        self.assertEqual((media.state, len(media.coverage)), ("partial", 3))
        self.assertEqual(observation(media, draft(first, second))["end"], second)
        self.assertEqual(observation(media, draft(after_gap))["start"]["missing_cameras"], ["rgb_6"])
        for record in (draft(first, later), draft(blank), draft(later, after_gap)):
            with self.assertRaisesRegex(ValueError, "가시 구간"):
                observation(media, record)


@unittest.skipUnless(FIXTURES, "requires the approved staged CPU overview")
class TechnicalReferenceTests(unittest.TestCase):
    def setUp(self):
        self.scratch = TemporaryDirectory(dir=TECH_ROOT, prefix="independent-test-")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.expert = self.root / "some-expert"
        self.capture = Path(FIXTURES)
        self.app = app_for(self.expert, self.capture, self.root, technical=True)
        self.client = session(self.app)
        self.path = get(self.client, TEST_API).json["attempts"][0]["url"]
        response = get(self.client, self.path)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.item = response.json
        self.frame = self.item["media"]["frames"][0]

    def test_blind_single_role_and_separate_permissions(self):
        for endpoint in (TEST_API, self.path, self.item["media"]["url"]):
            self.assertEqual(get(self.app.test_client(), endpoint).status_code, 401)
        self.assertEqual(post(self.app.test_client(), self.path, {}).status_code, 401)
        self.assertEqual(get(self.client, REAL_API).status_code, 404)
        range_response = get(self.client, self.item["media"]["url"], headers={"Range": "bytes=0-31"})
        with range_response:
            self.assertEqual((range_response.status_code, len(range_response.data)), (206, 32))
            self.assertIn("no-store", range_response.headers["Cache-Control"])
        for endpoint in ("/api/collections", "/api/versions", "/api/failure-queue", "/api/pilot/native-captures",
                         self.path + "/events", self.path + "/diagnosis", self.path + "/artifacts/outcome.json"):
            self.assertEqual(get(self.client, endpoint).status_code, 404)
        self.assertEqual(post(self.client, "/api/versions/current", {}).status_code, 404)
        self.assertFalse(self.expert.exists())
        self.assertEqual(set(self.item), {"route", "manifest_sha256", "media", "state", "technical", "write_enabled", "v1_export"})
        self.assertEqual(set(self.item["media"]), {"state", "sha256", "frames", "coverage", "url"})
        self.assertEqual(set(self.frame), {"pts_us", "world_frame", "observation_id", "missing_cameras", "simulation_time_us", "route_time_us"})
        with self.assertRaisesRegex(ValueError, "원본 저장소"):
            app_for(self.expert, DEV10_STORE, self.root, technical=True)
        with self.assertRaisesRegex(ValueError, "원본 저장소"):
            app_for(self.expert, self.capture, REFERENCE_ROOT / "research", technical=False)

    def test_empty_completion_then_reopen_and_observation_history_without_automatic_event(self):
        complete = action(self.item, "complete", result="no_observations", confirmed_coverage=True)
        response = post(self.client, self.path, complete)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["state"]["completion"],
                         {"result": "no_observations", "coverage": self.item["media"]["coverage"],
                          "video_state": self.item["media"]["state"]})
        self.assertEqual(post(self.client, self.path, complete).status_code, 200)
        self.assertEqual(post(self.client, self.path, action(self.item, "reopen", 1)).status_code, 201)
        annotate = action(self.item, "observe", 2, observation_id=None, observation=draft(self.frame))
        result = post(self.client, self.path, annotate)
        self.assertEqual(result.status_code, 201)
        key = annotate["operation_id"]
        self.assertIsNone(result.json["state"]["observations"][key]["actor_id"])
        self.assertIn("positive_actor_unconfirmed", result.json["v1_export"]["reasons"])
        change = action(self.item, "observe", 3, observation_id=key,
                        observation=draft(self.frame, deferred=True, note="Technical only"))
        revised = post(self.client, self.path, change)
        entry = revised.json["state"]["history"][-1]
        self.assertEqual((entry["revision"], entry["previous_revision"], entry["reviewer"], entry["record_scope"]),
                         (4, 3, "blind-verifier", "synthetic_test"))
        self.assertEqual(entry["changes"]["note"], {"previous": "", "current": "Technical only"})
        self.assertFalse(entry["expert_eligible"] or entry["official_statistics_eligible"])
        self.assertEqual(entry["evaluation_run_id"], self.path.split("/")[-3])
        self.assertEqual(entry["attempt_id"], self.path.split("/")[-2])
        self.assertEqual(entry["manifest_sha256"], self.path.split("/")[-1])
        self.assertIn("unresolved_review", revised.json["v1_export"]["reasons"])
        self.assertFalse(revised.json["v1_export"]["serializable"])
        tear = action(self.item, "withdraw", 4, observation_id=key)
        state = post(self.client, self.path, tear).json["state"]
        self.assertEqual((state["revision"], state["observations"]), (5, {}))
        self.assertEqual(state["history"][-1]["changes"]["note"]["previous"], "Technical only")
        with sqlite3.connect(self.root / "technical.sqlite3") as db:
            for sql in ("UPDATE reference_log SET entry = '{}'", "DELETE FROM reference_log"):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "Append-only"):
                    db.execute(sql)
        other = app_for(self.expert, self.capture, self.root, technical=True, username="other-reviewer")
        self.assertEqual(get(session(other, "other-reviewer"), self.path).json["state"]["revision"], 0)
        self.assertFalse(self.expert.exists())

    def test_unknown_scope_invalid_anchor_and_stale_or_duplicate_changes(self):
        original = action(self.item, "observe", observation_id=None, observation=draft(self.frame))
        for url in (self.path.replace(self.path.split("/")[-3], "wrong-run"), self.path.replace(self.path.split("/")[-2], "wrong-attempt")):
            self.assertEqual(post(self.client, url, original).status_code, 404)
        self.assertEqual(post(self.client, self.path.rsplit("/", 1)[0]+"/"+"a"*64, original).status_code, 409)
        self.assertEqual(post(self.client, self.path, dict(original, manifest_sha256="a"*64)).status_code, 409)
        self.assertEqual(post(self.client, self.path, dict(original, media_sha256="a"*64)).status_code, 400)
        for field, value in (("world_frame", self.frame["world_frame"]+1), ("pts_us", 1), ("observation_id", "other")):
            wrong = dict(original["observation"], start=dict(anchor(self.frame), **{field: value}))
            self.assertEqual(post(self.client, self.path, dict(original, observation=wrong)).status_code, 400)
        self.assertEqual(post(self.client, self.path, original).status_code, 201)
        self.assertEqual(post(self.client, self.path, original).status_code, 200)
        self.assertEqual(post(self.client, self.path, dict(original, expected_revision=1)).status_code, 409)
        self.assertEqual(post(self.client, self.path, dict(original, operation_id=uuid4().hex)).status_code, 409)
        self.assertEqual(post(self.client, self.path, dict(original, operation_id=uuid4().hex, expected_revision=1)).status_code, 409)
        self.assertEqual(get(self.client, self.path).json["state"]["revision"], 1)

    def test_optional_burden_is_bound_to_the_idempotent_saved_operation(self):
        burden = {"schema": BURDEN_SCHEMA, "foreground_ms": 7864,
                  "interactions": dict.fromkeys(BURDEN_INTERACTIONS, 0) | {"frame_select": 2, "mark": 3}}
        payload = action(self.item, "observe", observation_id=None, observation=draft(self.frame), review_burden=burden)
        created = post(self.client, self.path, payload)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json["state"]["history"][0]["review_burden"], burden)
        retry = post(self.client, self.path, payload)
        self.assertEqual((retry.status_code, retry.json), (200, created.json))
        self.assertEqual(post(self.client, self.path, payload | {"review_burden": burden | {"foreground_ms": 8000}}).status_code, 409)
        self.assertEqual(post(self.client, self.path, {key: value for key, value in payload.items()
                                                     if key != "review_burden"}).status_code, 409)
        self.assertEqual(post(self.client, self.path, payload | {"operation_id": uuid4().hex}).status_code, 409)
        completed = action(self.item, "complete", 1, result="with_observations", confirmed_coverage=True)
        result = post(self.client, self.path, completed)
        self.assertEqual(result.status_code, 201)
        history = result.json["state"]["history"]
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["review_burden"], burden)
        self.assertNotIn("review_burden", history[1])
        logged_out = self.app.test_client()
        self.assertEqual(post(logged_out, self.path, payload).status_code, 401)

    def test_rejects_unversioned_out_of_range_and_non_summary_burden(self):
        valid = {"schema": BURDEN_SCHEMA, "foreground_ms": 0, "interactions": dict.fromkeys(BURDEN_INTERACTIONS, 0)}
        bad = [None, "legacy"]
        for key, value in (("schema", "future"), ("foreground_ms", -1), ("foreground_ms", True), ("foreground_ms", 0.5),
                           ("foreground_ms", 86_400_001), ("absolute_timestamp", "forbidden")):
            bad.append(valid | {key: value})
        for key, value in (("play", False), ("frame_select", 1_000_001), ("pause", -1), ("key_content", "forbidden"), ("save", 1)):
            item = deepcopy(valid)
            item["interactions"][key] = value
            bad.append(item)
        bad.append(valid | {"interactions": {}})
        for index, item in enumerate(bad):
            with self.subTest(index=index):
                payload = action(self.item, "complete", result="no_observations", confirmed_coverage=True, review_burden=item)
                self.assertEqual(post(self.client, self.path, payload).status_code, 400)
        self.assertEqual(get(self.client, self.path).json["state"]["revision"], 0)
        response = post(self.client, self.path,
                        action(self.item, "complete", result="no_observations", confirmed_coverage=True, review_burden=valid))
        self.assertEqual((response.status_code, response.json["state"]["history"][0]["review_burden"]), (201, valid))

    def test_concurrent_new_records_commit_one_revision(self):
        def submit(number):
            change = action(self.item, "observe", observation_id=None, observation=draft(self.frame, note=str(number)))
            return post(session(self.app), self.path, change).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, range(2))), [201, 409])
        self.assertEqual(get(self.client, self.path).json["state"]["revision"], 1)


@unittest.skipUnless(os.environ.get("EVO_TEST_INDEPENDENT_REAL"), "requires the registered Dev10 read-only check")
class OfficialReferenceTests(unittest.TestCase):
    def test_write_requires_exact_approval_and_respects_read_only_override(self):
        ledger = REFERENCE_ROOT / "research"
        database = ledger / "human-reference.sqlite3"
        cases = {
            "default": ({}, False),
            "explicit": ({"independent_reference_read_only": True}, False),
            "mismatched_username": ({"independent_reference_approved_reviewer": "Blind-verifier"}, False),
            "operator_not_login": ({"independent_reference_approved_reviewer": "expert-owner"}, False),
            "empty_approval": ({"independent_reference_approved_reviewer": ""}, False),
            "approved": ({"independent_reference_approved_reviewer": "blind-verifier"}, True),
            "explicit_overrides_approval": ({"independent_reference_approved_reviewer": "blind-verifier",
                                             "independent_reference_read_only": True}, False),
        }
        self.assertFalse(database.exists())
        with TemporaryDirectory(dir=TECH_ROOT, prefix="independent-write-boundary-") as tmp:
            for name, (options, writable) in cases.items():
                with self.subTest(name=name), patch.object(ReferenceLedger, "append", autospec=True,
                                                          return_value=(project([]), True)) as append:
                    expert = Path(tmp) / name
                    app = app_for(expert, DEV10_STORE, ledger, technical=False, **options)
                    anonymous = app.test_client()
                    self.assertEqual(get(anonymous, REAL_API).status_code, 401)
                    self.assertEqual(post(anonymous, "/api/login", {"username": "expert-owner", "password": PASSWORD}).status_code, 401)
                    client = session(app)
                    listing = get(client, REAL_API).json["attempts"]
                    self.assertEqual(len(listing), 10)
                    details = {row["url"]: get(client, row["url"]).json for row in listing}
                    self.assertTrue(all(item["write_enabled"] is writable for item in details.values()))
                    self.assertTrue(all(item["state"]["revision"] == 0 for item in details.values()))
                    for path, item in list(details.items())[:1] if writable else details.items():
                        submission = action(item, "complete", result="no_observations", confirmed_coverage=True)
                        self.assertEqual(post(anonymous, path, submission).status_code, 401)
                        reply = post(client, path, submission)
                        self.assertEqual(reply.status_code, 201 if writable else 403, reply.get_data(as_text=True))
                        if writable:
                            append.assert_called_once()
                            _, key, scope, media, body = append.call_args.args
                            self.assertEqual(key, ("blind-verifier", *path.split("/")[-3:]))
                            self.assertEqual(scope["route_id"], item["route"])
                            self.assertEqual((media.sha256, body), (item["media"]["sha256"], submission))
                    if not writable:
                        append.assert_not_called()
                    self.assertFalse(expert.exists())
                    self.assertFalse(database.exists())

    def test_ten_seals_authentic_coverage_empty_and_read_only(self):
        ledger = REFERENCE_ROOT / "research"
        source = NativeCaptureStore(DEV10_STORE)
        receipts = sorted(DEV10_STORE.glob("sealed/*/*/data-capture-receipt.json"))
        original = {path: sha256(path.read_bytes()).digest() for path in receipts}
        database = ledger / "human-reference.sqlite3"
        self.assertFalse(database.exists(), "the technical test expects an unused research ledger")
        with TemporaryDirectory(dir=TECH_ROOT, prefix="independent-readonly-") as tmp:
            expert = Path(tmp) / "expert"
            app = app_for(expert, DEV10_STORE, ledger, technical=False, independent_reference_read_only=True)
            client = session(app)
            listing = get(client, REAL_API).json["attempts"]
            self.assertEqual(len(listing), 10)
            states = {}
            for row in listing:
                item = get(client, row["url"]).json
                self.assertFalse(item["write_enabled"])
                self.assertEqual(item["state"], {"revision": 0, "observations": {}, "completion": None, "history": []})
                self.assertFalse(item["v1_export"]["serializable"])
                self.assertIn("no_pre_attempt_matching_policy", item["v1_export"]["reasons"])
                self.assertEqual(post(client, row["url"], {}).status_code, 403)
                media = item["media"]
                with get(client, media["url"], headers={"Range": "bytes=0-31"}) as available:
                    self.assertEqual((available.status_code, len(available.data)), (206, 32))
                self.assertEqual(get(app.test_client(), media["url"], headers={"Range": "bytes=0-31"}).status_code, 401)
                states[row["route"]] = media["state"]
                run, attempt, digest = row["url"].split("/")[-3:]
                _, receipt, folder = source.read(run, attempt, digest)
                anchor_frame = media["frames"][1]
                frame = source.query(folder, receipt, "frame", anchor_frame["world_frame"])["observation"]
                for field in ("world_frame", "simulation_time_us", "route_time_us", "observation_id"):
                    self.assertEqual(anchor_frame[field], frame[field])
                for forbidden in (TEST_API, "/api/evaluation-catalog/overview", "/api/events",
                                  "/api/pilot/" + "/".join((run, attempt, digest))):
                    self.assertEqual(get(client, forbidden).status_code, 404)
            self.assertEqual(states.pop(2091), "partial")
            for route in (17569, 25378):
                self.assertEqual(states.pop(route), "preserved_partial")
            self.assertEqual(set(states.values()), {"complete"})
            self.assertFalse(expert.exists())
        self.assertFalse(database.exists())
        self.assertEqual({path: sha256(path.read_bytes()).digest() for path in receipts}, original)
