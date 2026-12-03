"""The selected runtime fan-out preserves the existing v0.1 path."""

from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

from test_phase6_level_c_observer import Harness
from test_phase6_observe import IDENTITY, produce, read_rows
from phase6_live import EvidenceAdapter
from phase6_level_c_runtime import RuntimeObserver, selected
from phase6_eval import LEVEL_C_SCHEMA, launch_baseline, write_json
from phase6_records import STREAMS
from phase6_tiers import TierRecorder


RUNS = Path(__file__).resolve().parents[1] / "runs"


def without_monotonic(row):
    return {k: v for k, v in row.items() if not k.endswith("monotonic_time_ns")}


class LevelCRuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=RUNS)
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)

    def test_fanout_receives_existing_snapshot_and_event_without_changing_primary(self):
        rows, snapshots = [], []

        def capture(manager, snapshot, clock, board, *, game_time_frame):
            self.assertEqual(snapshot.frame, clock.world_frame)
            self.assertEqual(game_time_frame, clock.world_frame)
            snapshots.append(snapshot.frame)
            raise RuntimeError("isolated fake sidecar exception")

        journal = Obj(
            issues=Counter(), row_cap=32, closed=False, header={}, output=self.project
        )
        candidate = Obj(
            journal=journal,
            official_event=rows.append,
            after_tick=capture,
            finish=lambda _: setattr(journal, "closed", True),
        )
        runtime = RuntimeObserver(candidate)
        off, _ = produce(self.project / "off")
        on, bundle = produce(self.project / "on", level_c=runtime)
        self.assertEqual(off.applied, on.applied)
        self.assertFalse(bundle.issues)
        self.assertEqual(snapshots, [10, 11, 12, 13, 14])
        self.assertEqual(runtime.calls, 5)
        self.assertEqual(journal.issues, {"runtime_sample_failed": 5})
        for stream in STREAMS:
            left, right = (self.project / name for name in ("off", "on"))
            self.assertEqual(
                list(map(without_monotonic, read_rows(left, stream))),
                list(map(without_monotonic, read_rows(right, stream))),
            )
        self.assertEqual(rows, read_rows(self.project / "on", "official_events"))
        self.assertTrue((self.project / "capture-timing.json").is_file())

    def test_registration_requires_flag_expected_path_and_frozen_plan(self):
        h = Harness(self.project, 3255)
        self.addCleanup(h.observer.finish, False)
        identity = h.identity
        run = self.project / identity.evaluation_batch_id
        context = run / "attempts/3255" / identity.attempt_id / "attempt.json"
        context.parent.mkdir(parents=True)
        write_json(context, {})
        output = run / "level-c-observations/3255" / identity.attempt_id
        output.parent.mkdir(parents=True)
        write_json(
            run / "run.json",
            {
                "run_id": identity.evaluation_batch_id,
                "set": "dev10",
                "route_ids": [3255],
                "phase6_level_c_observer": {
                    "schema": LEVEL_C_SCHEMA,
                    "role": "technical_validation_only",
                },
            },
        )
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(selected(context, identity, h.specs))
            self.assertFalse(output.exists())
        env = {
            "EVO_PHASE6_LEVEL_C_PROJECT_ROOT": str(self.project),
            "EVO_PHASE6_LEVEL_C_OUTPUT": str(context.parent / "unsafe"),
        }
        with patch.dict("os.environ", env, clear=True):
            self.assertIsNone(selected(context, identity, h.specs))
        self.assertFalse((context.parent / "unsafe").exists())
        env["EVO_PHASE6_LEVEL_C_OUTPUT"] = str(output)
        with patch.dict("os.environ", env, clear=True):
            runtime = selected(
                context, identity, h.specs, source_kind="cpu_contract_fixture"
            )
        self.assertIsNotNone(runtime)
        runtime.finish(False)
        self.assertTrue((output / "status.json").is_file())

    def test_launcher_passes_sidecar_environment_only_when_selected(self):
        runs = self.project / "CARLA/runs/native"
        commands = []
        for flag in (False, True):
            attempt = runs / str(flag) / "attempts/3255/a"
            attempt.mkdir(parents=True)
            args = Obj(
                runs_dir=runs,
                port=2000,
                tm_port=8000,
                server_pid=1,
                level_c_observer=flag,
                evidence_mode="full" if flag else "baseline",
                route_video=flag,
                six_camera_evidence=flag,
            )
            with patch(
                "phase6_eval.subprocess.run", return_value=Obj(returncode=0)
            ) as run:
                self.assertEqual(launch_baseline(self.project, 3255, attempt, args), 0)
            env = run.call_args.kwargs["env"]
            command = run.call_args.args[0].copy()
            command[command.index("--runs-dir") + 1] = "<separate Attempt>"
            commands.append(command)
            self.assertEqual("EVO_PHASE6_LEVEL_C_OUTPUT" in env, flag)
            for key in ("DETAILS", "CONTEXT", "ROUTE_VIDEO", "SIX_CAMERAS"):
                self.assertEqual(f"EVO_PHASE6_{key}" in env, flag)
            self.assertNotIn("EVO_PHASE6_FULL_REFERENCE", env)
            if flag:
                self.assertEqual(
                    Path(env["EVO_PHASE6_LEVEL_C_OUTPUT"]),
                    runs / "True/level-c-observations/3255/a",
                )
        self.assertEqual(commands[0], commands[1])

    def test_full_capture_and_sidecar_preserve_applied_controls_and_official_events(
        self,
    ):
        evidence_dir = self.project / "evidence"
        tier_dir = self.project / "tiers"
        evidence = EvidenceAdapter(
            evidence_dir, IDENTITY, details=True, full_reference=False
        )
        tiers = TierRecorder(tier_dir, IDENTITY, overview=True, cameras=True)
        copied = []
        captured = []
        journal = Obj(
            issues=Counter(), row_cap=32, closed=False, header={}, output=self.project
        )
        candidate = Obj(
            journal=journal,
            official_event=copied.append,
            after_tick=lambda *args, **kwargs: captured.append(
                kwargs["game_time_frame"]
            ),
            finish=lambda _: setattr(journal, "closed", True),
        )
        off, off_bundle = produce(self.project / "off")
        on, on_bundle = produce(
            self.project / "full",
            evidence=evidence,
            tiers=tiers,
            level_c=RuntimeObserver(candidate),
        )
        self.assertEqual(on.applied, off.applied)
        self.assertEqual(captured, [10, 11, 12, 13, 14])
        self.assertEqual(journal.issues, {})
        for stream in ("controls", "predictions", "official_events"):
            self.assertEqual(
                list(map(without_monotonic, read_rows(off_bundle.root, stream))),
                list(map(without_monotonic, read_rows(on_bundle.root, stream))),
            )
        self.assertEqual(copied, read_rows(on_bundle.root, "official_events"))
        self.assertTrue(read_rows(evidence_dir, "signals"))
        self.assertTrue(read_rows(evidence_dir, "clips"))
        tiers_status = json.loads((tier_dir / "status.json").read_bytes())
        self.assertGreater(tiers_status["route_video"]["frame_count"], 0)
        self.assertTrue(read_rows(tier_dir, "camera-clips"))
