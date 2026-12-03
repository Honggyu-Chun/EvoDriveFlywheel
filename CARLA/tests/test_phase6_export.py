"""CPU contract test for the producer, actual codec, source provenance and staged intake."""

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

import numpy as np

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "probe"))
import phase6_eval as runner  # noqa: E402
import phase6_export as export  # noqa: E402
from phase6_hooks import Observers  # noqa: E402
from phase6_live import EvidenceAdapter  # noqa: E402
from phase6_records import Clock, Identity, JsonlBundle, Recorder  # noqa: E402
from phase6_tiers import CAMERAS, TierRecorder  # noqa: E402
from test_phase6_eval import official  # noqa: E402


BATCH = "12345678123456781234567812345678"
PROVENANCE = "CPU contract fixture with synthetic world clocks and optional historical official bytes"


def fixture_rig():
    from lead.api.py123d_log_api import CAMERA_ID_BY_LEAD_INDEX

    camera_ids = list(CAMERA_ID_BY_LEAD_INDEX.values())
    return Obj(
        policy=Obj(input_cameras=camera_ids, config=Obj(use_radar_detection=False)),
        sensor_interface=Obj(_sensors_objects=dict.fromkeys(CAMERAS)),
        lead_config=Obj(
            expert=Obj(
                sensor_rig=Obj(
                    cameras=[
                        {
                            "width": 384,
                            "height": 384,
                            "fov": 60,
                            "pos": [0, 0, 2.25],
                            "rot": [0, 0, k * 60],
                        }
                        for k in range(6)
                    ]
                )
            ),
            evaluation=Obj(inference=Obj(jpeg_quality=90)),
        ),
        _camera_metadatas={
            key: Obj(
                intrinsics=Obj(fx=330, fy=330, cx=192, cy=192),
                camera_to_imu_se3=Obj(transformation_matrix=np.eye(4)),
            )
            for key in camera_ids
        },
    )


def build_fixture(
    root,
    *,
    mode="light",
    reference=False,
    original=None,
    failed=False,
    large=False,
    index=1,
    route=27529,
    overview=False,
    six=False,
    dropped_sample=False,
    missing_tile=False,
    unfinished_tiers=False,
    observation_context=None,
    metric_inputs=None,
    route_timeout_case=None,
):
    batch = f"{int(BATCH, 16) + index - 1:032x}"
    attempt_id = f"000001-{index:032x}"
    identity = Identity.for_attempt(batch, route, attempt_id)
    run = root / "cpu-run" / batch
    attempt = run / "attempts" / str(route) / attempt_id
    attempt.mkdir(parents=True)
    pinned = runner.read_json(runner.MANIFEST)
    plan = {
        "schema": pinned["schema"],
        "run_id": batch,
        "data_role": "evaluation_only",
        "protocol": pinned["protocol"],
        "model": pinned["model"],
        "set": "set_a",
        "manifest_sha256": runner.sha256(runner.MANIFEST),
        "route_ids": [route],
        "routes": [
            entry for entry in pinned["sets"]["set_a"] if entry["route"] == route
        ],
        "baseline_sha256": "b" * 64,
        "probe_sha256": "c" * 64,
        "source_kind": "cpu_contract_fixture",
        "fixture_provenance": PROVENANCE,
    }
    wanted = mode != "baseline" or reference or overview or six
    if wanted:
        plan["phase6_observer"] = {
            "schema": "phase6/v0.1",
            "hooks_sha256": "a" * 64,
            "records_sha256": "d" * 64,
        }
    if mode == "full" or reference:
        plan["phase6_evidence"] = {
            "mode": mode,
            "full_reference": reference,
            "sources": {
                name: "e" * 64
                for name in ("phase6_live.py", "phase6_evidence.py", "phase6_video.py")
            },
        }
    if overview or six:
        plan["phase6_video_tiers"] = {
            "mode": mode,
            "route_video": overview,
            "six_camera_evidence": six,
            "sources": {name: "e" * 64 for name in runner.TIER_SOURCES},
        }
    runner.write_json(run / "run.json", plan)
    runner.write_json(
        attempt / "attempt.json", {"run_id": batch, "route": route, **asdict(identity)}
    )
    if original is not None:
        destination = attempt / "historical-example/evaluation/checkpoint_endpoint.json"
        destination.parent.mkdir(parents=True)
        shutil.copyfile(original, destination)
    elif not failed:
        checkpoint = official(attempt, route)
        if metric_inputs is not None:
            result = runner.read_json(checkpoint)
            result["_checkpoint"]["records"][0]["infractions"]["collisions_vehicle"] = (
                metric_inputs.get("official_messages", ["synthetic collision signal"])
            )
            runner.write_json(checkpoint, result)
    disposition = runner.outcome(attempt, route, 1 if failed else 0)
    runner.write_json(attempt / "outcome.json", disposition)
    if not wanted or failed:
        return run, attempt

    bundle = JsonlBundle(attempt / "phase6", identity, "cpu_contract_fixture")
    scenario_id = "scenario:1"
    recorder = Recorder(
        identity,
        bundle,
        [
            {
                "scenario_id": scenario_id,
                "name": "CPU fixture scenario",
                "type": "PedestrianCrossing",
            },
        ],
    )
    capture = None
    tier_capture = (
        TierRecorder(attempt / "phase6-tiers", identity, overview=overview, cameras=six)
        if overview or six
        else None
    )
    rig = fixture_rig() if six else None
    if rig is not None:
        tier_capture.load(rig)
    if mode == "full" or reference:
        capture = EvidenceAdapter(
            attempt / "phase6-evidence",
            identity,
            details=mode == "full",
            full_reference=reference,
            tier_events=tier_capture.request if six else None,
        )
    pixels = np.zeros((384, 384, 4), np.uint8)
    settings = metric_inputs or {}
    native_event = None
    for i in range(settings.get("ticks", 12)):
        frame = 200 + i
        stamp = Clock(frame, 12_000_000 + i * 50_000, 2_000_000 + i * 50_000, 300 + i)
        tags = set(CAMERAS) if tier_capture else {"rgb_2"}
        if dropped_sample and i == 5:
            tags.clear()
        if missing_tile and i == 5:
            tags.discard("rgb_6")
        pose, lane = observation_context(stamp) if observation_context else (None, None)
        obs = recorder.observe(
            stamp,
            {tag: (frame, stamp.simulation_time_us) for tag in tags},
            expected=CAMERAS if tier_capture else (),
            pose=pose,
            lane=lane,
        )
        if tier_capture:
            tier_capture.stage(
                stamp,
                obs,
                {
                    tag: (frame, pixels + int(tag[-1]) * 20, stamp.simulation_time_us)
                    for tag in tags
                },
            )
            if six and tier_capture.pending is not None:
                tier_capture.pending["context"] = {
                    "state": "observed",
                    "coordinate_frame": "carla_world",
                    "source": "explicit CPU fixture",
                    "town": "Town04",
                    "lane": lane,
                    "ego_actor_id": 1,
                    "actors": [
                        {
                            "actor_id": 42,
                            "type_id": "vehicle.fixture",
                            "origin_world_m": [1, 2, 0],
                        },
                        {
                            "actor_id": 43,
                            "type_id": "walker.pedestrian.fixture",
                            "origin_world_m": [3, 2, 0],
                        },
                        {
                            "actor_id": 44,
                            "type_id": "traffic.traffic_light",
                            "origin_world_m": [4, 2, 3],
                            "raw_state": "Green",
                        },
                    ],
                }
                tier_capture.model(
                    {
                        "rgb": np.full((1, 3, 8, 16), i, np.float32),
                        "speed": np.array([1.5], np.float32),
                    }
                )
        if capture:
            capture.stage(stamp, obs, (frame, pixels), stamp.simulation_time_us)
        pred = recorder.predict(
            stamp,
            {
                "frame": "tfv6_plan_ego",
                "route_xy_m": [[2, 0.4]],
                "waypoints_xy_m": None,
                "missing_reasons": {"waypoints_xy_m": "fixture"},
            },
        )
        command = recorder.generate_control(
            stamp, {"steer": 0.1}, {"prediction_id": pred}
        )
        applied = recorder.apply_control(stamp, command, {"steer": 0.1})
        if capture:
            capture.applied(stamp, applied)
            capture.tick(stamp)
        if tier_capture:
            tier_capture.prediction(
                pred, Obj(semantic=np.zeros((1, 2, 3), np.float32)), rig
            )
            tier_capture.tick(
                stamp,
                *(capture.applied_for(stamp) if capture else (None, "not requested")),
            )
        if mode == "full":
            active = any(
                lower <= i < upper
                for lower, upper in settings.get("risk_intervals", ((0, 9),))
            )
            recorder.exposure(
                stamp,
                scenario_id,
                active=active,
                exposed=None,
                valid=None,
                outcome="unresolved",
                evidence={"actor_ids_alive": [9] if active else []},
            )
            samples = (
                {
                    9: (
                        {
                            "gap_m": 5.0,
                            "closing_mps": 10.0,
                            "applicable": not settings.get("normal_yield", False),
                        },
                        {"scenario_id": scenario_id},
                    )
                }
                if active
                else {}
            )
            capture.risks(stamp, samples)
        if large:
            recorder.official_event(
                stamp,
                f"test:{frame}",
                occurred_frame=frame,
                event_type="MIN_SPEED_INFRACTION",
                criterion="fixture",
                actor_id=None,
                payload={"message": "x" * 410_000},
            )
        if i == 5 and mode == "full" and settings.get("native_event", True):
            infractions = (disposition.get("official_record") or {}).get(
                "infractions", {}
            )
            messages = infractions.get("vehicle_blocked", [])
            event_type = "VEHICLE_BLOCKED" if messages else "COLLISION_VEHICLE"
            message = messages[0] if messages else "synthetic collision signal"
            original_key = "criterion:1/event:1"
            actor = settings.get("event_actor", 42)
            occurred_offset = settings.get("occurred_offset", 0)
            occurred = frame - occurred_offset
            native_event = (original_key, event_type, message, actor, occurred)
            event = recorder.official_event(
                stamp,
                original_key,
                occurred_frame=occurred,
                event_type=event_type,
                criterion="fixture_criterion",
                actor_id=actor,
                payload={"message": message},
            )
            if settings.get("emit_official", True):
                capture.official(
                    stamp,
                    event,
                    actor,
                    event_type,
                    {
                        "original_event_key": original_key,
                        "criterion": "fixture_criterion",
                        "native_event_id": None,
                        "occurred_world_frame": occurred,
                        "occurred_simulation_time_us": stamp.simulation_time_us
                        - occurred_offset * 50_000,
                        "occurred_route_time_us": stamp.route_time_us
                        - occurred_offset * 50_000,
                        "message": message,
                    },
                )
        if i == 7 and native_event is not None and settings.get("revision"):
            original_key, event_type, message, actor, occurred = native_event
            recorder.official_event(
                stamp,
                original_key,
                event_type=event_type,
                criterion="fixture_criterion",
                actor_id=actor,
                occurred_frame=occurred,
                payload={
                    "message": message,
                    "revision_note": "synthetic updated metadata",
                },
            )
        if i == 8 and native_event is not None and settings.get("conflicting_group"):
            _, event_type, message, actor, occurred = native_event
            recorder.official_event(
                stamp,
                "criterion:1/second-source",
                event_type=event_type,
                criterion="fixture_criterion",
                actor_id=actor,
                occurred_frame=occurred,
                payload={"message": message},
            )
        if route_timeout_case and i == settings.get("ticks", 12) - 1:

            class RouteTimeoutBehavior:
                timeout = True
                status = Obj(name="SUCCESS")

            ego = Obj(id=1)
            node = RouteTimeoutBehavior()
            node._ego_vehicle = ego
            tree = Obj(status=Obj(name="FAILURE"), children=[node])
            manager = Obj(
                scenario_tree=tree,
                scenario=Obj(scenario_tree=tree, timeout_node=node),
                _running=False,
                _timestamp_last_run=stamp.simulation_time_us / 1e6,
            )
            hook = Observers(
                recorder, bundle, {}, None, Obj(get_frame=lambda: frame), None, capture
            )
            hook.manager, hook.ego = manager, ego
            for phase in (
                ("after_tick", "after_stop")
                if route_timeout_case == "transition"
                else ("after_stop",)
            ):
                hook.sample_route_timeout(
                    manager,
                    stamp,
                    hook.terminal_route_timeout(manager),
                    phase=phase,
                    transition=phase == "after_tick",
                )
        if capture:
            capture.progress()
        if tier_capture:
            tier_capture.progress()
    bundle.finish(True)
    if capture:
        capture.finish(True)
    if tier_capture and not unfinished_tiers:
        tier_capture.finish(True)
    return run, attempt


def reseal(bundle, change):
    path = bundle / "manifest.json"
    value = json.loads(path.read_bytes())
    change(value)
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


class ExportContractTests(unittest.TestCase):
    def setUp(self):
        work = TOOLS.parents[1]
        scratch = runner.project_path(work, work / "CARLA/runs")
        scratch.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "export-store"

    def seal(self, **kwargs):
        run, attempt = build_fixture(self.root, **kwargs)
        receipt = export.export_attempt(
            self.root, run, attempt, self.store, fixture=True
        )
        return run, attempt, receipt, Path(receipt["path"])

    def test_legacy_fixture_bytes_and_cpu_source_not_admitted_as_carla(self):
        old = TOOLS.parent / "tests/fixtures/p6-sim-v01/manifest.json"
        self.assertEqual(
            runner.sha256(old),
            "69d16396ed04017428e33bcc7a5d3d89822564444a97f453afbc29ca8f57f8dc",
        )
        _, _, receipt, bundle = self.seal()
        with self.assertRaisesRegex(ValueError, "explicitly allow CPU"):
            export.inspect(bundle, receipt["manifest_sha256"])
        new_seal = reseal(bundle, lambda m: m.update(source_kind="carla_evaluation"))
        with self.assertRaisesRegex(ValueError, "cannot be promoted"):
            export.inspect(bundle, new_seal)

    def test_extended_front_window_seals_and_reports_original_timestamps(self):
        from phase6_trigger_metrics import evaluate_batch

        run, attempt, receipt, bundle = self.seal(
            mode="full",
            metric_inputs={
                "ticks": 352,
                "risk_intervals": [(240, 249)],
                "native_event": False,
                "official_messages": [],
            },
        )
        report = evaluate_batch(
            self.root, [(bundle, receipt["manifest_sha256"])], allow_fixture=True
        )
        (raw,) = [
            row
            for row in report["attempts"][0]["retained_evidence"]
            if row["kind"] == "front_source_jpeg"
        ]
        (video,) = [
            row
            for row in report["attempts"][0]["retained_evidence"]
            if row["kind"] == "front_encoded_video"
        ]
        self.assertEqual(raw["requested_route_window_us"], [4_000_000, 19_300_000])
        self.assertEqual(raw["retained_route_bounds_us"], [4_000_000, 19_250_000])
        self.assertEqual(len(raw["retained_frame_keys"]), 62)
        self.assertEqual(
            [row[:3] for row in video["retained_frame_keys"]],
            raw["retained_frame_keys"],
        )
        self.assertEqual(video["encoded_retention_of_sealed_jpeg_frames"]["value"], 1)
        self.assertEqual(raw["state"], "COMPLETE")

    def test_verifier_rejects_forged_onset_actor_window_and_frame_cap(self):
        run, attempt = build_fixture(
            self.root,
            mode="full",
            metric_inputs={
                "ticks": 352,
                "risk_intervals": [(240, 249)],
                "native_event": False,
                "official_messages": [],
            },
        )
        folder = attempt / "phase6-evidence"
        signals, raw, encoded, status = (
            folder / name
            for name in (
                "signals.jsonl",
                "clip-jpeg.jsonl",
                "clips.jsonl",
                "status.json",
            )
        )
        cases = (
            (
                signals,
                "bounded observed candidate onset",
                lambda rows: next(
                    row for row in rows if row["phase"] == "detected"
                ).update(onset_route_time_us=13_950_000),
            ),
            (
                signals,
                "matching observed risk candidate",
                lambda rows: next(
                    row for row in rows if row["phase"] == "detected"
                ).update(actor_id=99),
            ),
            (
                raw,
                "clip window differs",
                lambda rows: rows[0].update(requested_start_route_time_us=3_950_000),
            ),
            (
                raw,
                "unsupported clip frame count",
                lambda rows: rows[0]["frames"].append(rows[0]["frames"][-1]),
            ),
            (
                encoded,
                "invalid clip PTS mapping",
                lambda rows: rows[0]["pts"].append(rows[0]["pts"][-1]),
            ),
            (
                status,
                "unknown front clip window contract",
                lambda rows: rows[0].update(front_clip_window="other-version"),
            ),
            (
                status,
                "clip window differs",
                lambda rows: rows[0].pop("front_clip_window"),
            ),
        )
        for path, expected, mutate in cases:
            with self.subTest(path=path.name, expected=expected):
                original = path.read_bytes()
                rows = (
                    [json.loads(line) for line in original.splitlines()]
                    if path.suffix == ".jsonl"
                    else [json.loads(original)]
                )
                try:
                    mutate(rows)
                    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                    with self.assertRaisesRegex(ValueError, expected):
                        export.export_attempt(
                            self.root, run, attempt, self.store, fixture=True
                        )
                finally:
                    path.write_bytes(original)

    def test_legacy_level_b_window_remains_verifiable(self):
        run, attempt = build_fixture(
            self.root,
            mode="full",
            metric_inputs={"native_event": False, "official_messages": []},
        )
        folder = attempt / "phase6-evidence"
        status = runner.read_json(folder / "status.json")
        status.pop("front_clip_window")
        runner.write_json(folder / "status.json", status)
        # The fixture starts inside both pre-windows, so the same original frames
        # are valid for detection-only history.
        for name in ("clip-jpeg.jsonl", "clips.jsonl"):
            path = folder / name
            row = json.loads(path.read_text())
            row["requested_start_route_time_us"] = (
                row["signal"]["route_time_us"] - 10_000_000
            )
            path.write_text(json.dumps(row) + "\n")
        receipt = export.export_attempt(
            self.root, run, attempt, self.store, fixture=True
        )
        export.inspect(
            Path(receipt["path"]), receipt["manifest_sha256"], allow_fixture=True
        )

    def test_native_identity_validates_optional_runner_commit_and_source_digests(self):
        run, attempt = build_fixture(self.root, mode="baseline")
        plan_path = run / "run.json"
        plan = runner.read_json(plan_path)
        metadata = runner.read_json(attempt / "attempt.json")
        # Exercise native admission logic in memory without publishing a native bundle.
        native = {
            key: value
            for key, value in plan.items()
            if key not in ("source_kind", "fixture_provenance")
        }
        native.update(
            baseline_sha256=runner.sha256(runner.BASELINE),
            probe_sha256=runner.sha256(runner.PROBE),
        )
        legacy = export.source_identity(native, metadata, export.KINDS[0])
        claim = runner.current_runner_provenance()
        previous = (
            runner.runner_git(runner.RUNNER_REPO, "rev-parse", "HEAD^").strip().decode()
        )
        for commit in (claim["commit"], previous):
            proof = claim | {
                "commit": commit,
                "sources": runner.committed_runner_sources(runner.RUNNER_REPO, commit),
            }
            self.assertEqual(
                export.source_identity(
                    native | {"phase6_runner": proof}, metadata, export.KINDS[0]
                ),
                legacy,
            )

        for name in runner.RUNNER_SOURCES:
            wrong = claim | {"sources": claim["sources"] | {name: "0" * 64}}
            with self.assertRaisesRegex(
                ValueError, "differs from the committed source blobs"
            ):
                export.source_identity(
                    native | {"phase6_runner": wrong}, metadata, export.KINDS[0]
                )
        for wrong in (
            None,
            claim | {"commit": "F" * 40},
            claim | {"unexpected": "extra key"},
            claim | {"sources": claim["sources"] | {"injected.py": "1" * 64}},
        ):
            with self.assertRaisesRegex(
                ValueError, "Invalid Phase 6 Runner provenance"
            ):
                export.source_identity(
                    native | {"phase6_runner": wrong}, metadata, export.KINDS[0]
                )
        with self.assertRaisesRegex(ValueError, "Git source is unavailable"):
            export.source_identity(
                native | {"phase6_runner": claim | {"commit": "0" * 40}},
                metadata,
                export.KINDS[0],
            )

    def test_gitless_verify_requires_external_runner_pin_and_exact_archive_files(self):
        run, attempt = build_fixture(self.root, mode="baseline")
        plan_path = run / "run.json"
        claim = runner.current_runner_provenance()
        runner.write_json(
            plan_path, runner.read_json(plan_path) | {"phase6_runner": claim}
        )
        receipt = export.export_attempt(
            self.root, run, attempt, self.store, fixture=True
        )
        sealed = Path(receipt["path"])
        value, _ = export.inspect(
            sealed, receipt["manifest_sha256"], allow_fixture=True
        )
        self.assertEqual(value["source_kind"], "cpu_contract_fixture")

        archive = self.root / "gitless-source-archive"
        shutil.copytree(
            TOOLS, archive / "CARLA/tools", ignore=shutil.ignore_patterns("__pycache__")
        )
        shutil.copyfile(runner.MANIFEST, archive / "CARLA/phase6_routes.json")
        self.assertFalse((archive / ".git").exists())
        argv = [
            sys.executable,
            "-B",
            str(archive / "CARLA/tools/phase6_export.py"),
            "--project-root",
            str(self.root),
            "verify",
            "--bundle",
            str(sealed),
            "--expected-sha256",
            receipt["manifest_sha256"],
        ]

        def invoke(*args):
            return subprocess.run([*argv, *args], capture_output=True, text=True)

        no_pin = invoke("--allow-fixture")
        self.assertEqual(no_pin.returncode, 2, no_pin.stderr)
        self.assertIn("own Git checkout or an external commit pin", no_pin.stderr)
        wrong_pin = invoke("--allow-fixture", "--expected-runner-commit", "f" * 40)
        self.assertEqual(wrong_pin.returncode, 2, wrong_pin.stderr)
        self.assertIn("differs from the external pin", wrong_pin.stderr)
        pin = ("--expected-runner-commit", claim["commit"])
        blocked = invoke(*pin)
        self.assertEqual(blocked.returncode, 2, blocked.stderr)
        self.assertIn("explicitly allow CPU", blocked.stderr)
        verified = invoke("--allow-fixture", *pin)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertEqual(
            json.loads(verified.stdout)["source_kind"], "cpu_contract_fixture"
        )
        for name in runner.RUNNER_SOURCES:
            path = archive / name
            original = path.read_bytes()
            path.write_bytes(original + b"\n# changed only in archive fixture\n")
            denied = invoke("--allow-fixture", *pin)
            self.assertEqual(denied.returncode, 2, denied.stderr)
            self.assertIn(
                f"archive source differs from the declared SHA-256: {name}",
                denied.stderr,
            )
            path.write_bytes(original)

    def test_full_media_codec_receipt_and_immutable_same_id(self):
        run, attempt, receipt, sealed = self.seal(mode="full", reference=True)
        manifest, length = export.inspect(
            sealed, receipt["manifest_sha256"], allow_fixture=True
        )
        self.assertEqual(length, receipt["bytes"])
        self.assertEqual(manifest["evidence"]["reference_frames"], 12)
        self.assertEqual(manifest["evidence"]["detections"], 2)
        self.assertEqual(manifest["evidence"]["clip_media"], "partial")
        self.assertEqual(manifest["evidence"]["full_reference"], "complete")
        self.assertTrue(
            all(
                not v
                for k, v in receipt["statistics"].items()
                if k.endswith("eligible")
            )
        )
        self.assertEqual(
            manifest["files"][export.OFFICIAL]["sha256"],
            runner.read_json(attempt / "outcome.json")["official_artifact"]["sha256"],
        )

        data_store = self.root / "data-fixture-store"
        taken = export.receive(
            self.root,
            sealed,
            data_store,
            receipt["manifest_sha256"],
            allow_fixture=True,
        )
        self.assertTrue(taken["created"])
        self.assertFalse(
            export.receive(
                self.root,
                sealed,
                data_store,
                receipt["manifest_sha256"],
                allow_fixture=True,
            )["created"]
        )
        bad_store = self.root / ".phase6-data-w3-transfer/evaluation-pilot"
        with self.assertRaisesRegex(ValueError, "cannot enter the live"):
            export.receive(
                self.root,
                sealed,
                bad_store,
                receipt["manifest_sha256"],
                allow_fixture=True,
            )

        second_store = self.root / "other-export"
        plan = runner.read_json(run / "run.json")
        runner.write_json(run / "run.json", {**plan, "started_at": "other-timestamp"})
        other = export.export_attempt(
            self.root, run, attempt, second_store, fixture=True
        )
        with self.assertRaisesRegex(ValueError, "different seal"):
            export.receive(
                self.root,
                Path(other["path"]),
                data_store,
                other["manifest_sha256"],
                allow_fixture=True,
            )
        self.assertEqual(
            runner.sha256(Path(taken["path"]) / "manifest.json"),
            receipt["manifest_sha256"],
        )

    def test_missing_mode_and_error_are_distinct(self):
        _, _, ok, complete = self.seal(mode="light")
        light, _ = export.inspect(complete, ok["manifest_sha256"], allow_fixture=True)
        self.assertEqual(light["telemetry"]["streams"]["official_events"], "no_records")
        self.assertEqual(light["evidence"]["state"], "not_requested")
        _, _, failed, broken = self.seal(mode="full", failed=True, index=2)
        error, _ = export.inspect(broken, failed["manifest_sha256"], allow_fixture=True)
        self.assertEqual(error["official"]["state"], "missing_error")
        self.assertEqual(error["telemetry"]["state"], "missing_error")
        self.assertEqual(error["evidence"]["state"], "missing_error")

    def test_baseline_needs_no_empty_or_fabricated_sidecar(self):
        _, _, receipt, sealed = self.seal(mode="baseline")
        manifest, _ = export.inspect(
            sealed, receipt["manifest_sha256"], allow_fixture=True
        )
        self.assertEqual(manifest["telemetry"]["state"], "not_requested")
        self.assertEqual(
            set(manifest["files"]),
            {"run.json", "attempt.json", "outcome.json", export.OFFICIAL},
        )

    def test_stream_larger_than_legacy_4mb_is_validated(self):
        _, _, receipt, sealed = self.seal(large=True)
        manifest, _ = export.inspect(
            sealed, receipt["manifest_sha256"], allow_fixture=True
        )
        self.assertGreater(
            manifest["files"]["phase6/official_events.jsonl"]["bytes"], 4 * 1024**2
        )
        self.assertEqual(manifest["telemetry"]["records"]["official_events"], 12)

    def test_explicitly_unreadable_producer_stream_is_partial(self):
        run, attempt = build_fixture(self.root, large=True)
        path = attempt / "phase6/manifest.json"
        original = runner.read_json(path)
        original["capture_state"] = "partial"
        original["files"]["official_events.jsonl"] = {
            "bytes": None,
            "sha256": None,
            "missing_reason": "sidecar unreadable",
        }
        runner.write_json(path, original)
        runner.write_json(
            attempt / "phase6/status.json",
            {
                "state": "partial",
                "reason": "capture incomplete",
                "issues": {"sidecar_hash_read_failed": 1},
            },
        )
        receipt = export.export_attempt(
            self.root, run, attempt, self.store, fixture=True
        )
        bundled, _ = export.inspect(
            Path(receipt["path"]), receipt["manifest_sha256"], allow_fixture=True
        )
        self.assertEqual(
            bundled["telemetry"]["streams"]["official_events"], "missing_error"
        )
        self.assertEqual(
            bundled["telemetry"]["missing_reasons"]["official_events.jsonl"],
            "sidecar unreadable",
        )
        self.assertNotIn("phase6/official_events.jsonl", bundled["files"])
        self.assertGreater(
            (attempt / "phase6/official_events.jsonl").stat().st_size, 4 * 1024**2
        )

    def test_invented_run_and_frame_refs_rejected(self):
        run, attempt = build_fixture(self.root)
        predictions = attempt / "phase6/predictions.jsonl"
        entries = [json.loads(line) for line in predictions.read_bytes().splitlines()]
        entries[0]["world_frame"] = 123456
        predictions.write_text("".join(json.dumps(row) + "\n" for row in entries))
        original = runner.read_json(attempt / "phase6/manifest.json")
        original["files"]["predictions.jsonl"] = {
            "bytes": predictions.stat().st_size,
            "sha256": runner.sha256(predictions),
        }
        runner.write_json(attempt / "phase6/manifest.json", original)
        with self.assertRaisesRegex(ValueError, "unrecorded world frame"):
            export.export_attempt(self.root, run, attempt, self.store, fixture=True)
        self.assertFalse(any((self.store / "sealed").iterdir()))
        wrong = runner.read_json(attempt / "attempt.json")
        runner.write_json(
            attempt / "attempt.json", {**wrong, "evaluation_run_id": "b" * 32}
        )
        with self.assertRaisesRegex(ValueError, "Run/Attempt identity"):
            export.export_attempt(self.root, run, attempt, self.store, fixture=True)

    def test_digest_role_scope_and_extra_bytes_rejected(self):
        _, _, receipt, sealed = self.seal()
        official_file = sealed / export.OFFICIAL
        before = official_file.read_bytes()
        official_file.write_bytes(before + b" ")
        with self.assertRaisesRegex(ValueError, "file size or SHA"):
            export.inspect(sealed, receipt["manifest_sha256"], allow_fixture=True)
        official_file.write_bytes(before)
        extra = sealed / "credentials"
        extra.symlink_to(self.root / "no-such-file")
        with self.assertRaisesRegex(ValueError, "symlink"):
            export.inspect(sealed, receipt["manifest_sha256"], allow_fixture=True)
        extra.unlink()
        altered = reseal(
            sealed, lambda m: m["files"][export.OFFICIAL].update(role="video")
        )
        with self.assertRaisesRegex(ValueError, "role or bytes"):
            export.inspect(sealed, altered, allow_fixture=True)

    def test_pts_tampering_rejected_even_if_file_digest_is_resealed(self):
        _, _, _, sealed = self.seal(mode="full", reference=True)
        rel = "phase6-evidence/reference-pts.jsonl"
        data = sealed / rel
        entries = [json.loads(line) for line in data.read_bytes().splitlines()]
        entries[1]["pts"] += 10
        data.write_text("".join(json.dumps(row) + "\n" for row in entries))

        def new_size(manifest):
            item = manifest["files"][rel]
            manifest["payload_bytes"] += data.stat().st_size - item["bytes"]
            item.update(bytes=data.stat().st_size, sha256=runner.sha256(data))

        altered = reseal(sealed, new_size)
        with self.assertRaisesRegex(ValueError, "packet PTS"):
            export.inspect(sealed, altered, allow_fixture=True)

    def test_aggregate_cap_protects_existing_seal(self):
        _, _, receipt, sealed = self.seal(mode="baseline")
        other_run, other_attempt = build_fixture(self.root, mode="baseline", index=2)
        with patch.object(export, "PILOT_LIMIT", receipt["bytes"] + 2):
            with self.assertRaisesRegex(ValueError, "aggregate sealed budget"):
                export.export_attempt(
                    self.root, other_run, other_attempt, self.store, fixture=True
                )
        self.assertEqual(
            runner.sha256(sealed / "manifest.json"), receipt["manifest_sha256"]
        )

    def test_resealed_statistical_promotion_is_rejected(self):
        _, _, _, sealed = self.seal(mode="baseline")
        altered = reseal(
            sealed, lambda m: m["statistics"].update(final_statistics_eligible=True)
        )
        with self.assertRaisesRegex(ValueError, "eligibility differs"):
            export.inspect(sealed, altered, allow_fixture=True)

    def test_route_overview_is_independent_and_keeps_sparse_pts(self):
        _, _, receipt, sealed = self.seal(
            mode="baseline", overview=True, dropped_sample=True
        )
        manifest, _ = export.inspect(
            sealed, receipt["manifest_sha256"], allow_fixture=True
        )
        self.assertEqual(manifest["profile"]["mode"], "baseline")
        self.assertEqual(manifest["evidence"]["state"], "not_requested")
        overview = manifest["video_tiers"]["route_video"]
        self.assertEqual(overview["state"], "partial")
        self.assertEqual(overview["frames"], 2)
        mapping = [
            json.loads(line)
            for line in (sealed / overview["pts"]).read_text().splitlines()
        ]
        self.assertEqual([row["pts"] for row in mapping], [0, 500])
        self.assertEqual([row["world_frame"] for row in mapping], [200, 210])
        self.assertEqual(
            mapping[1]["capture"]["gap_from_previous_simulation_us"], 500_000
        )
        self.assertTrue(all(not row["capture"]["repeated_frame"] for row in mapping))
        self.assertIn("overview_camera_or_jpeg_unavailable", overview["reasons"])

    def test_browser_derivative_keeps_sparse_pts_and_has_separate_sha(self):
        from phase6_browser_audit import audit

        _, _, _, sealed = self.seal(mode="light", overview=True, dropped_sample=True)
        original = sealed / "phase6-tiers/route.mkv"
        timeline = sealed / "phase6-tiers/route-pts.jsonl"
        derivative = self.root / "derived-only.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-n",
                "-threads",
                "1",
                "-i",
                str(original),
                "-an",
                "-vsync",
                "0",
                "-c:v",
                "libx264",
                "-bf",
                "0",
                "-threads",
                "1",
                "-pix_fmt",
                "yuv420p",
                str(derivative),
            ],
            check=True,
        )
        audit_result = audit(self.root, original, derivative, timeline)
        self.assertNotEqual(
            audit_result["original"]["sha256"], audit_result["browser"]["sha256"]
        )
        self.assertEqual(
            [entry["world_frame"] for entry in audit_result["frames"]], [200, 210]
        )
        flattened = self.root / "flattened.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-n",
                "-threads",
                "1",
                "-i",
                str(original),
                "-an",
                "-vf",
                "setpts=N/(4*TB)",
                "-vsync",
                "0",
                "-c:v",
                "libx264",
                "-bf",
                "0",
                "-threads",
                "1",
                str(flattened),
            ],
            check=True,
        )
        with self.assertRaisesRegex(ValueError, "closed a source gap"):
            audit(self.root, original, flattened, timeline)

    def test_unfinished_overview_seals_verified_prefix_without_claiming_video(self):
        _, _, receipt, sealed = self.seal(
            mode="light", overview=True, unfinished_tiers=True
        )
        manifest, _ = export.inspect(
            sealed, receipt["manifest_sha256"], allow_fixture=True
        )
        self.assertEqual(
            manifest["video_tiers"]["route_video"],
            {"state": "partial", "reason": "tier_status_unfinalized", "frames": 3},
        )
        self.assertNotIn("phase6-tiers/route.mkv", manifest["files"])
        self.assertIn("phase6-tiers/route-jpeg/200.jpg", manifest["files"])

    def test_six_camera_clips_with_exact_forward_input_and_missing_tile(self):
        _, _, receipt, sealed = self.seal(
            mode="full", reference=True, overview=True, six=True, missing_tile=True
        )
        bundle, _ = export.inspect(
            sealed, receipt["manifest_sha256"], allow_fixture=True
        )
        self.assertEqual(bundle["evidence"]["full_reference"], "complete")
        self.assertEqual(bundle["video_tiers"]["six_camera_evidence"]["events"], 2)
        self.assertEqual(bundle["video_tiers"]["route_video"]["frames"], 3)
        clips = [
            json.loads(line)
            for line in (sealed / "phase6-tiers/camera-clips.jsonl")
            .read_text()
            .splitlines()
        ]
        rows = [r for clip in clips for r in clip["frames"]]
        captured = [r["capture"] for r in rows]
        self.assertTrue(any(c["missing_cameras"] == ["rgb_6"] for c in captured))
        self.assertTrue(
            all(
                c["model_input"]["fields"]["rgb"]["state"] == "exact_pack"
                for c in captured
            )
        )
        self.assertTrue(
            all(
                c["auxiliary"]["radar_predictions"]["state"] == "configured_off"
                for c in captured
            )
        )
        self.assertTrue(
            all(
                c["applied_control"]["prediction_id"] == c["generated_prediction_id"]
                for c in captured
            )
        )
        self.assertEqual(
            bundle["files"]["phase6-tiers/route.mkv"]["role"], "route_overview_video"
        )
        self.assertEqual(
            bundle["files"]["phase6-evidence/reference.mkv"]["role"],
            "full_reference_video",
        )

    def test_resealed_camera_clock_tampering_is_rejected(self):
        _, _, _, sealed = self.seal(mode="light", overview=True)
        name = "phase6-tiers/route-frames.jsonl"
        path = sealed / name
        contents = [json.loads(line) for line in path.read_text().splitlines()]
        contents[0]["capture"]["cameras"]["rgb_6"]["sensor_time_us"] += 10
        path.write_text("".join(json.dumps(row) + "\n" for row in contents))

        def change(manifest):
            entry = manifest["files"][name]
            manifest["payload_bytes"] += path.stat().st_size - entry["bytes"]
            entry.update(bytes=path.stat().st_size, sha256=runner.sha256(path))

        new = reseal(sealed, change)
        with self.assertRaisesRegex(ValueError, "camera frame/time"):
            export.inspect(sealed, new, allow_fixture=True)


if __name__ == "__main__":
    unittest.main()
