"""Route Timeout result and evidence checks without admitting new CARLA data."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_capture_index import index_capture
from phase6_evaluation_overview import OFFICIAL, OFFICIAL_ROUTE_INFRACTION_KEYS
from phase6_ingest import Conflict, PROJECT_ROOT
from phase6_live import CARLA, TEST, file_identity
from phase6_native_capture import NativeCaptureStore
from phase6_native_infra import NativeSeal
from phase6_route_timeout import CLOCK_MISSING, CRITERION, EVENT_ID, EVENT_KEY, EVENT_TYPE, MESSAGE, OFFICIAL_EVENTS, SIGNALS, SOURCE_KIND

ORIGIN = "https://timeout-fixture.test"
OBSERVATIONS = "phase6/observations.jsonl"
FIRST = {"world_frame": 19, "simulation_time_us": 950_000, "route_time_us": 550_000}
SCOPE = {"evaluation_batch_id": "timeout-fixture-batch", "evaluation_run_id": "timeout-fixture-run",
         "attempt_id": "timeout-fixture-attempt", "route_id": 27529}
FILES = {OFFICIAL: "official_evaluator_json", "run.json": "run_manifest", "attempt.json": "attempt_manifest",
         "outcome.json": "evaluator_disposition", OFFICIAL_EVENTS: "official_events_jsonl",
         SIGNALS: "candidate_failure_signals", OBSERVATIONS: "observations_jsonl"}


class FixtureStore:
    """Supply fixture bytes at the Store.read test seam. This never admits a bundle."""
    index = staticmethod(NativeCaptureStore.index)
    query = NativeCaptureStore.query
    series = NativeCaptureStore.series

    def __init__(self, root):
        self.root = root
        self.cases = {}
        self.kind = CARLA

    def add(self, seal, bundle, *, eligible=True):
        run, attempt = (seal.scope[key] for key in ("evaluation_run_id", "attempt_id"))
        target = self.root / "sealed" / run / attempt
        target.mkdir(parents=True)
        index = bundle.parent / "replay.sqlite"
        index_capture(bundle, seal.files, index)
        states = seal.meta
        receipt = {**seal.scope, **{key: states[key] for key in ("source_kind", "official", "telemetry", "evidence")},
                   "manifest_sha256": seal.digest, "data_role": "evaluation_only", "expert_eligible": False,
                   "public_result_eligible": False, "statistics_eligible": False,
                   "statistics": {"official_route_result_eligible": eligible}, "execution_state": json.loads(
                       (bundle / "outcome.json").read_bytes())["state"],
                   "index_identity": file_identity(index), "file_identity": {name: file_identity(bundle / name) for name in seal.files}}
        if "video_tiers" in states:
            receipt["video_tiers"] = states["video_tiers"]
        self.cases[run, attempt] = seal, receipt, bundle

    def read(self, run, attempt, expected=None):
        if (run, attempt) not in self.cases:
            raise FileNotFoundError(attempt)
        case = self.cases[run, attempt]
        if expected not in (None, case[0].digest):
            raise Conflict("fixture seal does not match")
        return case


def context(transition=True):
    occurred = {"occurred_" + key: value if transition else None for key, value in FIRST.items()}
    missing = None if transition else CLOCK_MISSING
    node = {**SCOPE, **FIRST, **{"first_seen_" + key: stamp for key, stamp in FIRST.items()}, **occurred,
            "occurred_time_missing_reason": missing, "event_id": EVENT_ID, "original_event_key": EVENT_KEY, "event_type": EVENT_TYPE,
            "criterion": CRITERION, "revision": 1, "actor_id": None, "native_event_id": None, "criterion_subject_id": 1,
            "payload": {"message": MESSAGE, "values": {"source": SOURCE_KIND, "native_timeout": True,
                         "phase": "after_tick" if transition else "after_stop", "transition_observed": transition}}}
    source = {**FIRST, **occurred, "occurred_time_missing_reason": missing, "kind": SOURCE_KIND,
              "original_event_key": EVENT_KEY, "criterion": CRITERION, "native_event_id": None, "message": MESSAGE}
    signal = {"event_id": EVENT_ID, "event_type": EVENT_TYPE, "phase": "detected", "level": "A", "actor_id": None,
              "route_time_us": FIRST["route_time_us"], "source": source}
    return node, signal


def build_fixture(root, *, events=(), signals=(), eligible=True, kind=CARLA, change=None, observation=None):
    bundle = root / "source/bundle"
    bundle.mkdir(parents=True)
    record = {"route_id": "RouteScenario_27529_rep0", "status": "Failed - Agent timed out", "num_infractions": 1,
              "infractions": {**dict.fromkeys(OFFICIAL_ROUTE_INFRACTION_KEYS, []), "route_timeout": [MESSAGE]},
              "scores": {"score_composed": 24, "score_route": 24, "score_penalty": 1}}
    checkpoint = {"eligible": True, "entry_status": "Finished", "_checkpoint": {"progress": [1, 1], "records": [deepcopy(record)]}}
    run = {"run_id": SCOPE["evaluation_batch_id"], "route_ids": [27529], "data_role": "evaluation_only",
           "routes": [{"route": 27529, "town": "TestTown", "scenario": "CPU fixture"}]}
    attempt = {**SCOPE, "route": 27529, "run_id": SCOPE["evaluation_batch_id"]}
    outcome = {"state": "driving_failed", "official_record": record}
    if change:
        change(record, checkpoint, run, attempt, outcome)
    files = {}

    def write(name, value):
        path = bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        encoded = ("".join(json.dumps(row) + "\n" for row in value) if name.endswith(".jsonl") else json.dumps(value)).encode()
        path.write_bytes(encoded)
        files[name] = {"role": FILES[name], "bytes": len(encoded), "sha256": sha256(encoded).hexdigest()}

    write(OFFICIAL, checkpoint)
    write("run.json", run)
    write("attempt.json", attempt)
    write("outcome.json", {**outcome, "official_artifact": files[OFFICIAL]})
    write(OBSERVATIONS, [observation if observation is not None else {**SCOPE, **FIRST}])
    if events:
        write(OFFICIAL_EVENTS, events)
    if signals:
        write(SIGNALS, signals)
    meta = {**SCOPE, "source_kind": kind, "files": files, "telemetry": {"state": "complete"},
            "evidence": {"state": "no_records"}, "official": {"state": "present"}}
    raw = json.dumps(meta).encode()
    (bundle / "manifest.json").write_bytes(raw)
    seal = NativeSeal(meta, raw, sha256(raw).hexdigest())
    store = FixtureStore(root / "test-catalog")
    store.add(seal, bundle, eligible=eligible)
    return store, seal


def application(store, root, username="timeout-fixture", password="fixture"):
    credentials = {"username": username, "password_hash": generate_password_hash(password), "secret_key": "isolated-test-only"}
    with patch("phase6_native_capture.NativeCaptureStore", return_value=store):
        return create_app(root, username, credentials, "verification", pilot_native_capture_root=store.root)


class RouteTimeoutConsumerTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=PROJECT_ROOT, prefix="route-timeout-consumer-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.next_case = 0

    def case(self, **options):
        self.next_case += 1
        root = self.root / str(self.next_case)
        store, seal = build_fixture(root, **options)
        self.app = application(store, root / "expert")
        self.client = self.app.test_client()
        self.assertEqual(self.client.post("/api/login", base_url=ORIGIN,
                                        json={"username": "timeout-fixture", "password": "fixture"}).status_code, 200)
        self.scope = {**{"run": SCOPE["evaluation_run_id"], "attempt": SCOPE["attempt_id"]}, "sha": seal.digest}
        self.native = f"/api/pilot/{self.scope['run']}/{self.scope['attempt']}/{seal.digest}"
        return self.get("/api/failure-queue?failure_type=ROUTE_TIMEOUT&official_failure=confirmed").json["groups"]

    def get(self, url, **query):
        return self.client.get(url, base_url=ORIGIN, query_string=query or None)

    def test_checkpoint_only_shows_source_without_a_native_event_or_replay(self):
        row, = self.case()
        self.assertEqual((row["group"], row["official_failure"]), ("route_result", "confirmed"))
        self.assertEqual(row["route_timeout"], {"basis": "checkpoint_only", "message": MESSAGE, "detection": None})
        self.assertTrue(all(row[key] is None for key in ("event_id", "actor_id", "first_seen", "occurred", "anchor", "replay_url")))
        self.assertEqual(row["evidence"]["media_windows"], [])
        with self.get(row["official_checkpoint_url"]) as response:
            self.assertEqual(response.json["_checkpoint"]["records"][0]["infractions"]["route_timeout"], [MESSAGE])
        self.assertEqual(self.app.test_client().get(row["official_checkpoint_url"], base_url=ORIGIN).status_code, 401)
        self.assertEqual(self.get("/api/failure-queue/attempt", **self.scope).json["groups"], [])
        self.assertEqual(self.get(self.native + "/events").json["events"], [])
        self.assertEqual(self.get(self.native + "/series", event_id=EVENT_ID).status_code, 404)
        self.assertEqual(self.get("/api/failure-queue/replay", source="native", event=EVENT_ID, **self.scope).status_code, 404)
        self.assertEqual(self.client.post("/api/versions/preview", base_url=ORIGIN,
                                        json={"revision": 0, "splits": {self.scope["run"]: "train"}}).status_code, 400)

    def test_observed_transition_stop_and_uninspected_light_are_distinct(self):
        for transition, detected in ((True, True), (False, True), (True, False)):
            with self.subTest(transition=transition, detected=detected):
                node, signal = context(transition)
                row, = self.case(events=[node], signals=[signal] if detected else [])
                self.assertEqual(row["group"], "official")
                self.assertEqual(row["route_timeout"]["basis"], "node_observed")
                self.assertEqual(row["first_seen"], FIRST)
                self.assertEqual(row["anchor"], FIRST)
                self.assertEqual(row["occurred"], FIRST if transition else None)
                self.assertEqual(row["route_timeout"]["detection"], FIRST if detected else None)
                self.assertIsNone(row["actor_id"])
                self.assertEqual(len(row["warning_rows"]), int(detected))
                replay = "/api/failure-queue/replay?" + urlsplit(row["replay_url"]).query
                self.assertEqual(self.get(replay).json["anchor"], FIRST)
                self.assertEqual(self.get(replay.replace(row["manifest_sha256"], "0" * 64)).status_code, 409)
                markers = self.get(self.native + "/series", event_id=EVENT_ID).json["markers"]
                self.assertEqual(sum(item["type"] == "failure_detection" for item in markers), int(detected))
                occurrence = next(item for item in markers if item["basis"] == "occurred")
                self.assertEqual(occurrence["world_frame"], FIRST["world_frame"] if transition else None)

    def test_wrong_signal_is_not_bound_and_wrong_node_falls_back_to_checkpoint(self):
        node, signal = context()
        for changes in ({"actor_id": 1}, {"event_id": "off:other"}, {"event_type": "SCENARIO_TIMEOUT"},
                        {"source": {**signal["source"], "kind": "bench2drive_traffic_event"}},
                        {"source": {**signal["source"], "world_frame": 20}},
                        {"source": {**signal["source"], "occurred_world_frame": 18}},
                        {"source": {**signal["source"], "evaluation_run_id": "someone-else"}}):
            with self.subTest(changes=changes):
                row, = self.case(events=[node], signals=[{**signal, **changes}])
                self.assertEqual(row["group"], "official")
                self.assertIsNone(row["route_timeout"]["detection"])
                self.assertFalse(row["warning_rows"])
                self.assertFalse(any(row["type"] == "failure_detection" for row in self.get(self.native + "/series", event_id=EVENT_ID).json["markers"]))
        for nodes, observation in (([node, node], None), ([{**node, "actor_id": 1}], None),
                                   ([{**node, "criterion": "ScenarioTimeout"}], None),
                                   ([{**node, "evaluation_run_id": "someone-else"}], None),
                                   ([node], {**SCOPE, **FIRST, "simulation_time_us": 999})):
            with self.subTest(nodes=nodes, observation=observation):
                row, = self.case(events=nodes, signals=[signal], observation=observation)
                self.assertEqual(row["group"], "route_result")
                self.assertIsNone(row["replay_url"])

    def test_mismatched_or_ineligible_checkpoint_never_confirms(self):
        node, signal = context()
        variants = (
            lambda record, *_: record.update(num_infractions=0),
            lambda record, *_: record["infractions"].update(route_timeout=["Route timeout"]),
            lambda record, *_: record["infractions"].pop("scenario_timeouts"),
            lambda record, *_: record["infractions"].update(route_timeout=[MESSAGE, MESSAGE]),
            lambda record, checkpoint, *_: checkpoint.update(eligible=False),
            lambda record, checkpoint, *_: checkpoint["_checkpoint"]["records"][0].update(route_id="RouteScenario_25975_rep0"),
            lambda record, checkpoint, run, attempt, _: attempt.update(attempt_id="wrong-attempt"),
            lambda record, checkpoint, run, attempt, _: run.update(run_id="wrong-run"),
            lambda record, checkpoint, *rest: [value.update(status="Failed - TickRuntime")
                                                for value in (record, checkpoint["_checkpoint"]["records"][0])],
        )
        for variant in variants:
            with self.subTest(variant=variant):
                self.assertEqual(self.case(events=[node], signals=[signal], change=variant), [])
        self.assertEqual(self.case(events=[node], signals=[signal], eligible=False), [])
        self.assertEqual(self.case(events=[node], signals=[signal], kind=TEST), [])
