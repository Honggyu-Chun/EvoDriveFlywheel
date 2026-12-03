"""CPU contract tests for the Wave 1 runner. All evaluator outputs below are fixtures."""

from contextlib import redirect_stdout
from io import StringIO
import os
import stat
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import phase6_eval as runner  # noqa: E402
from phase6_frozen_inputs import SNAPSHOT, baseline_main  # noqa: E402


def official(attempt, route, status="Completed", entry="Finished", progress=(1, 1)):
    result = attempt / "baseline/evaluation/checkpoint_endpoint.json"
    result.parent.mkdir(parents=True, exist_ok=True)
    score = 100 if status == "Completed" else 28.67
    runner.write_json(
        result,
        {
            "entry_status": entry,
            "eligible": entry == "Finished",
            "_checkpoint": {
                "progress": list(progress),
                "records": [
                    {
                        "route_id": f"RouteScenario_{route}_rep0",
                        "status": status,
                        "scores": {
                            "score_route": score,
                            "score_penalty": 1.0,
                            "score_composed": score,
                        },
                        "infractions": {
                            "vehicle_blocked": [] if score == 100 else ["fixture"]
                        },
                    }
                ],
            },
        },
    )
    return result


class RunnerTests(unittest.TestCase):
    def setUp(self):
        test_root = runner.CARLA / "runs"
        test_root.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=test_root)
        self.addCleanup(temp.cleanup)
        self.runtime = Path(temp.name)
        self.runs = self.runtime / "CARLA/runs/w1"
        self.manifest = runner.read_json(runner.MANIFEST)
        self.routes = {
            row["route"]: row for rows in self.manifest["sets"].values() for row in rows
        }
        self.model = self.runtime / runner.MODEL
        self.model.mkdir(parents=True)
        self.lead = self.runtime / "TFv6/lead"
        self.xml = self.lead / runner.ROUTES
        self.xml.mkdir(parents=True)
        self.weight, self.config = (
            self.model / runner.WEIGHT,
            self.model / runner.CONFIG,
        )
        self.weight.write_bytes(b"pinned CPU weight")
        self.config.write_bytes(b"pinned CPU config")
        self.manifest["model"].update(
            checkpoint_sha256=runner.sha256(self.weight),
            config_sha256=runner.sha256(self.config),
        )
        for route, row in self.routes.items():
            path = self.xml / f"{route}.xml"
            path.write_text(f"<routes><route id='{route}'/></routes>")
            row["xml_sha256"] = runner.sha256(path)
        self.args = SimpleNamespace(
            runs_dir=self.runs,
            resume=None,
            reevaluate=None,
            set="set_a",
            route=None,
            port=2100,
            tm_port=8100,
            server_pid=1,
        )

    def execute(self, launches):
        with (
            patch.object(runner, "check_server"),
            patch.object(
                runner,
                "launch_baseline",
                side_effect=lambda runtime, route, attempt, args, **kw: launches(
                    runtime, route, attempt, args
                ),
            ) as launch,
            redirect_stdout(StringIO()),
        ):
            code = runner.execute(self.args, self.manifest, self.runtime, self.routes)
        return code, launch

    def git_sources(self):
        root = self.runtime / "runner-git-fixture"
        root.mkdir()
        runner.runner_git(root, "init", "-q")
        files = tuple(root / name for name in runner.RUNNER_SOURCES)
        files[0].parent.mkdir(parents=True)
        for path in files:
            path.write_text(f"# committed CPU example {path.name}\n")
        runner.runner_git(root, "add", "--", *runner.RUNNER_SOURCES)
        self.commit_cpu_sources(root)
        return root, files

    @staticmethod
    def commit_cpu_sources(root):
        runner.runner_git(
            root,
            "-c",
            "user.name=CPU Fixture",
            "-c",
            "user.email=cpu@example.invalid",
            "commit",
            "-qm",
            "CPU fixture commit",
            "--allow-empty",
        )

    def test_each_worktree_source_is_independently_verified_against_git(self):
        root, files = self.git_sources()
        claim = runner.verified_runner_checkout(root, files)
        self.assertEqual(claim["schema"], "phase6-evaluation-runner/v1")
        self.assertEqual(
            claim["commit"],
            runner.runner_git(root, "rev-parse", "HEAD").strip().decode(),
        )
        for name, path in zip(runner.RUNNER_SOURCES, files, strict=True):
            with self.subTest(name=name):
                blob = runner.runner_git(root, "show", f"{claim['commit']}:{name}")
                self.assertEqual(blob, path.read_bytes())
                self.assertEqual(claim["sources"][name], runner.sha256(path))
                path.write_bytes(blob + b"# dirty CPU mutation\n")
                with self.assertRaisesRegex(
                    ValueError, f"source differs from HEAD: {name}"
                ):
                    runner.verified_runner_checkout(root, files)
                path.write_bytes(blob)
        self.assertEqual(runner.verified_runner_checkout(root, files), claim)

    def test_dirty_runner_blocks_new_run_and_the_next_physical_child(self):
        root, files = self.git_sources()
        originals = [file.read_bytes() for file in files]

        def provenance():
            return runner.verified_runner_checkout(root, files)

        with patch.object(runner, "current_runner_provenance", side_effect=provenance):
            for file, original in zip(files, originals, strict=True):
                file.write_bytes(original + b"# edited before Run")
                with self.assertRaisesRegex(ValueError, "source differs from HEAD"):
                    self.execute(
                        lambda *args: self.fail("dirty Runner reached physical child")
                    )
                file.write_bytes(original)
            self.assertFalse(list(self.runs.glob("*/run.json")))
            launches = []

            def change_before_next(runtime, route, attempt, args):
                launches.append(route)
                official(attempt, route)
                files[1].write_bytes(originals[1] + b"# edited between routes")
                return 0

            with self.assertRaisesRegex(ValueError, "phase6_frozen_inputs.py"):
                self.execute(change_before_next)
        self.assertEqual(launches, [27529])
        self.assertFalse(list(self.runs.glob("*/attempts/25975/*/attempt.json")))

    def test_resume_requires_the_same_head_even_with_identical_source_bytes(self):
        root, files = self.git_sources()

        def provenance():
            return runner.verified_runner_checkout(root, files)

        with patch.object(runner, "current_runner_provenance", side_effect=provenance):
            self.execute(
                lambda runtime, route, attempt, args: official(attempt, route) and 0
            )
            run = next(path for path in self.runs.iterdir() if path.is_dir())
            plan = run / "run.json"
            before = plan.read_bytes()
            self.assertEqual(runner.read_json(plan)["phase6_runner"], provenance())
            self.args.resume, self.args.reevaluate = run.name, 27529
            self.commit_cpu_sources(root)
            self.assertEqual(
                runner.read_json(plan)["phase6_runner"]["sources"],
                provenance()["sources"],
            )
            with self.assertRaisesRegex(
                ValueError, "Resume Phase 6 Runner commit or source mismatch"
            ):
                self.execute(
                    lambda *args: self.fail("different HEAD reached physical child")
                )
            self.assertEqual(plan.read_bytes(), before)
            self.assertEqual(len(list((run / "attempts/27529").iterdir())), 1)

    def test_resume_rejects_missing_or_mismatched_runner_records_before_recovery(self):
        self.args.route = [27529]

        def interrupted(runtime, route, attempt, args):
            official(attempt, route)
            raise RuntimeError("fixture interrupted after official record")

        with self.assertRaisesRegex(RuntimeError, "fixture interrupted"):
            self.execute(interrupted)

        run = next(path for path in self.runs.iterdir() if path.is_dir())
        (attempt,) = (run / "attempts/27529").iterdir()
        plan_path = run / "run.json"
        lock_path = run / runner.RUNNER_LOCK
        original = runner.read_json(plan_path)
        claim = original["phase6_runner"]
        without_claim = {
            key: value for key, value in original.items() if key != "phase6_runner"
        }
        artifact = attempt / "baseline/evaluation/checkpoint_endpoint.json"
        raw = artifact.read_bytes()
        self.args.resume = run.name
        for plan, lock, expected in (
            (without_claim, claim, "Resume requires phase6_runner"),
            (original, None, "Resume requires phase6_runner"),
            (without_claim, None, "Resume requires phase6_runner"),
            (
                original,
                claim | {"commit": "0" * 40},
                "provenance differs from the Run lock",
            ),
        ):
            with self.subTest(plan_claim="phase6_runner" in plan, lock=lock):
                runner.write_json(plan_path, plan)
                if lock is None:
                    lock_path.unlink(missing_ok=True)
                else:
                    runner.write_json(lock_path, lock)
                for reevaluate in (None, 27529):
                    self.args.reevaluate = reevaluate
                    with self.assertRaisesRegex(ValueError, expected):
                        self.execute(
                            lambda *args: self.fail("unverified Run reached child")
                        )
                    self.assertFalse((attempt / "outcome.json").exists())
                    self.assertEqual(artifact.read_bytes(), raw)
                    self.assertEqual(
                        list((run / "attempts/27529").iterdir()), [attempt]
                    )
                self.assertEqual(runner.read_json(plan_path), plan)

    def test_select_single_ordered_and_disjoint(self):
        self.assertEqual(
            runner.select_routes(self.manifest, "dev10", [28198, 3514]), [3514, 28198]
        )
        self.assertEqual(runner.select_routes(self.manifest, "set_a", [25975]), [25975])
        for ids in ([27529], [3514, 3514], []):
            with self.assertRaisesRegex(ValueError, "Unknown, empty or duplicate"):
                runner.select_routes(self.manifest, "dev10", ids)

    def test_mismatched_assets_are_rejected(self):
        for name, label in (
            ("model_0030.pth", "Checkpoint"),
            ("config.yaml", "Model config"),
            ("3514.xml", "Route 3514 XML"),
        ):
            path = self.runtime / name
            path.write_text("fixture")
            expected = runner.sha256(path)
            self.assertEqual(runner.verify_file(path, expected, label), path)
            path.write_text("altered fixture")
            with self.assertRaisesRegex(ValueError, label):
                runner.verify_file(path, expected, label)

    def test_route_identity_and_dev10_order_checks(self):
        manifest = runner.read_json(runner.MANIFEST)
        public = self.runtime / "public.xml"
        first = ElementTree.Element("routes")
        bundle = self.runtime / runner.BUNDLE
        bundle.parent.mkdir(parents=True)
        split = self.runtime / runner.ROUTES
        split.mkdir(parents=True)
        for route_set, rows in manifest["sets"].items():
            for row in rows:
                root = ElementTree.Element("routes")
                route = ElementTree.SubElement(
                    root, "route", id=str(row["route"]), town=row["town"]
                )
                scenarios = ElementTree.SubElement(route, "scenarios")
                ElementTree.SubElement(scenarios, "scenario", type=row["scenario"])
                path = split / f"{row['route']}.xml"
                ElementTree.ElementTree(root).write(path)
                row["xml_sha256"] = runner.sha256(path)
                if route_set == "dev10":
                    first.append(route)
        ElementTree.ElementTree(first).write(public)
        bundle.write_bytes(public.read_bytes())
        manifest["benchmark_source"]["sha256"] = runner.sha256(public)
        manifest["benchmark_source"]["lead_bundle_sha256"] = runner.sha256(bundle)
        self.assertEqual(len(runner.checked_routes(manifest, self.runtime, public)), 12)
        row = manifest["sets"]["dev10"][0]
        path = split / "3514.xml"
        path.write_bytes(path.read_bytes().replace(b'id="3514"', b'id="9999"', 1))
        row["xml_sha256"] = runner.sha256(path)
        with self.assertRaisesRegex(ValueError, "Unexpected ID"):
            runner.checked_routes(manifest, self.runtime, public)
        first[:] = list(reversed(first))
        ElementTree.ElementTree(first).write(public)
        manifest["benchmark_source"]["sha256"] = runner.sha256(public)
        with self.assertRaisesRegex(ValueError, "Dev10 order"):
            runner.checked_routes(manifest, self.runtime, public)

    def test_cli_children_read_frozen_inputs_through_unmodified_baseline(self):
        import run_carla_baseline as baseline

        carla = self.runtime / "CARLA/sim"
        carla.mkdir(parents=True)
        (carla / "CarlaUE4.sh").touch()
        self.args.evidence_mode = "light"
        expected_routes = {
            route: (self.xml / f"{route}.xml").read_bytes() for route in (27529, 25975)
        }
        expected_weight, expected_config = (
            self.weight.read_bytes(),
            self.config.read_bytes(),
        )
        seen = []

        real_run, real_popen = runner.subprocess.run, baseline.subprocess.Popen

        def evaluator(command, *, cwd=None, env=None, **kw):
            if command[0] == "git":
                return real_popen(command, cwd=cwd, env=env, **kw)
            if cwd is None:
                self.assertEqual(command[0], "nvidia-smi")
                return Mock()
            self.assertEqual(Path(os.fspath(cwd)), self.lead)
            self.assertEqual(command[2:4], ["-m", "lead"])
            spec = Path(command[command.index("--routes") + 1])
            model = Path(command[command.index("--checkpoint") + 1])
            output = Path(command[command.index("--output-dir") + 1])
            route = int(spec.stem)
            self.assertEqual(spec.read_bytes(), expected_routes[route])
            self.assertEqual((model / runner.WEIGHT).read_bytes(), expected_weight)
            self.assertEqual((model / runner.CONFIG).read_bytes(), expected_config)
            self.assertEqual(Path(env["EVO_PHASE6_ROUTE_XML"]), spec)
            self.assertEqual(command[command.index("--traffic-manager-seed") + 1], "0")
            self.assertEqual(env["LEAD_CONFIG"], "")
            snapshot = model.parent
            self.assertEqual(snapshot.name, SNAPSHOT)
            for directory in (snapshot, model, spec.parent):
                self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o500)
                self.assertEqual(directory.stat().st_uid, os.geteuid())
            for file in (spec, model / runner.WEIGHT, model / runner.CONFIG):
                self.assertFalse(file.is_symlink())
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o400)
                self.assertEqual(file.stat().st_nlink, 1)
            seen.append((route, model, (model / runner.WEIGHT).stat().st_ino))
            if route == 27529:
                # Normal path replacement, followed by edits to the other inputs.
                replacement = self.weight.with_suffix(".tmp")
                replacement.write_bytes(b"changed weight")
                replacement.replace(self.weight)
                self.config.write_bytes(b"changed config")
                (self.xml / "25975.xml").write_bytes(b"changed route")
            output.mkdir()
            official(output.parents[1], route).rename(
                output / "checkpoint_endpoint.json"
            )
            return Mock(wait=Mock(return_value=0))

        def child(command, **kw):
            if command[0] == "git":
                return real_run(command, **kw)
            with (
                patch.object(sys, "argv", ["baseline", *command[4:]]),
                patch.dict(os.environ, kw["env"], clear=True),
            ):
                baseline_main(baseline)
            return SimpleNamespace(returncode=0)

        manifest = self.runtime / "cpu-manifest.json"
        runner.write_json(manifest, self.manifest)
        cli = [
            "phase6_eval",
            "--runtime-root",
            str(self.runtime),
            "--official-xml",
            str(self.runtime / "mock-public.xml"),
            "run",
            "--set",
            "set_a",
            "--runs-dir",
            str(self.runs),
            "--port",
            "2100",
            "--tm-port",
            "8100",
            "--server-pid",
            "1",
            "--evidence-mode",
            "light",
        ]
        with (
            patch.object(runner, "check_server"),
            patch.object(runner, "MANIFEST", manifest),
            patch.object(runner, "validate", return_value=self.routes) as validate,
            patch.object(runner.subprocess, "run", side_effect=child),
            patch.object(baseline.subprocess, "Popen", side_effect=evaluator),
            patch.object(baseline, "LEAD", self.lead),
            patch.object(baseline, "read_dotenv", return_value=str(carla)),
            patch.object(
                baseline.psutil,
                "Process",
                return_value=SimpleNamespace(name=lambda: "CarlaUE4"),
            ),
            patch.object(baseline, "sample_hardware"),
            patch.object(
                baseline,
                "summarize",
                return_value={"official_records": [{}], "moving_frames": 1},
            ),
            patch.object(sys, "argv", cli),
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(runner.main(), 0)
            self.assertFalse(validate.call_args.kwargs["resume"])
            run = next(path for path in self.runs.iterdir() if path.is_dir())
            claim = runner.current_runner_provenance()
            self.assertEqual(runner.read_json(run / "run.json")["phase6_runner"], claim)
            self.assertEqual(runner.read_json(run / runner.RUNNER_LOCK), claim)
            with patch.object(sys, "argv", [*cli, "--resume", run.name]):
                self.assertEqual(runner.main(), 0)
            self.assertTrue(validate.call_args.kwargs["resume"])
        self.assertEqual([number for number, *_ in seen], [27529, 25975])
        self.assertEqual(seen[0][1:], seen[1][1:])
        self.assertEqual(
            [
                runner.read_json(path)["state"]
                for path in sorted(self.runs.glob("*/attempts/*/*/outcome.json"))
            ],
            ["completed", "completed"],
        )

    def test_bad_source_copy_is_atomic_and_resume_prepares_verified_inputs(self):
        original = self.config.read_bytes()
        self.config.write_bytes(b"unverified bytes")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.execute(lambda *args: self.fail("bad source reached child"))
        run = next(path for path in self.runs.iterdir() if path.is_dir())
        self.assertFalse((run / SNAPSHOT).exists())
        self.assertFalse(list(run.glob(".input-stage-*")))
        self.assertFalse(list(run.glob("attempts/*/*/attempt.json")))

        self.config.write_bytes(original)
        self.args.resume = run.name
        code, launches = self.execute(
            lambda runtime, route, attempt, args: official(attempt, route) and 0
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            [call.args[1] for call in launches.call_args_list], [27529, 25975]
        )
        self.assertTrue((run / SNAPSHOT).is_dir())

    def test_drift_after_launch_preserves_raw_score_but_excludes_and_resumes(self):
        original = self.config.read_bytes()
        snapshots = []

        def altered(runtime, route, attempt, args):
            output = official(attempt, route)
            frozen = attempt.parents[2] / SNAPSHOT / "checkpoint/config.yaml"
            frozen.chmod(0o600)
            frozen.write_bytes(b"drift during evaluator")
            frozen.chmod(0o400)
            snapshots.append((output, output.read_bytes(), frozen))
            return 0

        code, launches = self.execute(altered)
        self.assertEqual(code, 1)
        self.assertEqual([call.args[1] for call in launches.call_args_list], [27529])
        ((checkpoint, raw, frozen),) = snapshots
        failure = checkpoint.parents[2] / "outcome.json"
        failed_bytes = failure.read_bytes()
        failed = runner.read_json(failure)
        self.assertEqual(failed["state"], "infrastructure_error")
        self.assertIsNone(failed["official_record"])
        self.assertEqual(
            failed["official_artifact"]["sha256"], runner.sha256(checkpoint)
        )

        run = checkpoint.parents[5]
        self.args.resume = run.name
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.execute(lambda *args: self.fail("damaged snapshot reached child"))
        frozen.chmod(0o600)
        frozen.write_bytes(original)
        frozen.chmod(0o400)
        inode = frozen.stat().st_ino
        # Resume uses the checked private inputs even if originals disappeared.
        self.weight.unlink()
        self.config.unlink()
        (self.xml / "25975.xml").unlink()
        code, launches = self.execute(
            lambda runtime, route, attempt, args: official(attempt, route) and 0
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            [call.args[1] for call in launches.call_args_list], [27529, 25975]
        )
        self.assertEqual(frozen.stat().st_ino, inode)
        self.assertEqual(failure.read_bytes(), failed_bytes)
        self.assertEqual(checkpoint.read_bytes(), raw)

    def test_resume_does_not_recover_unchecked_official_checkpoint_after_snapshot_drift(
        self,
    ):
        def crash(runtime, route, attempt, args):
            official(attempt, route)
            frozen = attempt.parents[2] / SNAPSHOT / "checkpoint/config.yaml"
            # Restore the exact bytes and permissions, but the inode change time advances.
            frozen.chmod(0o600)
            frozen.write_bytes(frozen.read_bytes())
            frozen.chmod(0o400)
            raise RuntimeError("CPU crash before outcome")

        with self.assertRaisesRegex(RuntimeError, "CPU crash"):
            self.execute(crash)
        run = next(path for path in self.runs.iterdir() if path.is_dir())
        self.args.resume = run.name
        code, launches = self.execute(
            lambda runtime, route, attempt, args: official(attempt, route) and 0
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            [call.args[1] for call in launches.call_args_list], [27529, 25975]
        )
        first, _ = sorted((run / "attempts/27529").iterdir())
        outcome = runner.read_json(first / "outcome.json")
        self.assertEqual(outcome["state"], "infrastructure_error")
        self.assertEqual(
            outcome["reason"], "frozen_input_continuity_unverified_after_interruption"
        )
        self.assertIsNone(outcome["official_record"])
        self.assertIsNotNone(outcome["official_artifact"])

    def test_resume_rejects_symlink_or_mutable_snapshot_even_with_exact_bytes(self):
        self.args.route = [27529]
        self.execute(
            lambda runtime, route, attempt, args: official(attempt, route) and 0
        )
        run = next(path for path in self.runs.iterdir() if path.is_dir())
        self.args.resume, self.args.reevaluate = run.name, 27529
        frozen = run / SNAPSHOT / "checkpoint/config.yaml"
        frozen.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "owner, mode or file type"):
            self.execute(lambda *args: self.fail("mutable snapshot reached child"))
        frozen.parent.chmod(0o700)
        frozen.unlink()
        frozen.symlink_to(self.config)
        frozen.parent.chmod(0o500)
        with self.assertRaisesRegex(ValueError, "owner, mode or file type"):
            self.execute(lambda *args: self.fail("linked snapshot reached child"))

    def test_run_path_rejects_the_pinned_agents_checkpoint_delimiter(self):
        self.args.runs_dir = self.runs / "unsafe+suffix"
        with self.assertRaisesRegex(ValueError, r"path cannot contain '\+'"):
            self.execute(lambda *args: self.fail("LEAD would truncate the path"))
        self.assertFalse(list(self.args.runs_dir.glob("*/run.json")))

    def test_same_run_cannot_resume_concurrently_through_a_different_port(self):
        self.args.route = [27529]
        self.execute(
            lambda runtime, route, attempt, args: official(attempt, route) and 0
        )
        run = next(path for path in self.runs.iterdir() if path.is_dir())
        self.args.resume, self.args.reevaluate = run.name, 27529
        self.args.port = 2200
        with (
            runner.lock(run / ".lock"),
            self.assertRaisesRegex(ValueError, "lock is held"),
        ):
            self.execute(lambda *args: self.fail("parallel Resume reached child"))
        self.assertEqual(len(list((run / "attempts/27529").iterdir())), 1)

    def test_legacy_resume_rejects_before_writing_recovery_or_new_attempt(self):
        run_id, attempt_id = "1" * 32, "000001-" + "2" * 32
        run = self.runs / run_id
        prior = run / "attempts/27529" / attempt_id
        prior.mkdir(parents=True)
        plan = runner.build_plan(
            self.args, self.manifest, self.routes, "set_a", [27529, 25975]
        )
        runner.write_json(
            run / "run.json", plan | {"run_id": run_id, "started_at": runner.utc_now()}
        )
        runner.write_json(prior / "attempt.json", {"attempt_id": attempt_id})
        source = official(prior, 27529)
        saved = {
            path: path.read_bytes()
            for path in [run / "run.json", prior / "attempt.json", source]
        }
        self.args.resume = run_id
        for reevaluate in (None, 27529):
            with self.subTest(reevaluate=reevaluate):
                self.args.reevaluate = reevaluate
                with self.assertRaisesRegex(ValueError, "exact archived Runner"):
                    self.execute(
                        lambda *args: self.fail("historical Run reached child")
                    )
                self.assertEqual({path: path.read_bytes() for path in saved}, saved)
                self.assertFalse((prior / "outcome.json").exists())
                self.assertFalse((run / "attempts/25975").exists())
                self.assertFalse((run / SNAPSHOT).exists())

    def test_sequential_resume_and_explicit_repeat(self):
        def launch(runtime, route, attempt, args):
            status = "Failed - Agent got blocked" if route == 27529 else "Completed"
            official(attempt, route, status)
            return int(route == 27529)

        code, calls = self.execute(launch)
        self.assertEqual(code, 0)
        self.assertEqual(
            [call.args[1] for call in calls.call_args_list], [27529, 25975]
        )
        run = next(folder for folder in self.runs.iterdir() if folder.is_dir())
        self.args.resume = run.name
        prior = next((run / "attempts/27529").iterdir())
        scored = runner.read_json(prior / "outcome.json")
        self.assertEqual(scored["state"], "driving_failed")
        self.assertEqual(scored["launcher_exit_code"], 1)
        original = (prior / scored["official_artifact"]["path"]).read_bytes()
        self.assertEqual(self.execute(launch)[1].call_count, 0)
        self.args.reevaluate = 27529
        self.assertEqual(self.execute(launch)[1].call_count, 1)
        self.assertEqual(len(list((run / "attempts/27529").iterdir())), 2)
        identities = [
            runner.read_json(path / "attempt.json")
            for path in (run / "attempts/27529").iterdir()
        ]
        self.assertEqual({row["evaluation_batch_id"] for row in identities}, {run.name})
        self.assertEqual(len({row["evaluation_run_id"] for row in identities}), 1)
        self.assertEqual(len({row["attempt_id"] for row in identities}), 2)
        self.assertEqual(
            (prior / scored["official_artifact"]["path"]).read_bytes(), original
        )

    def test_infrastructure_failure_does_not_stop_other_route(self):
        def launch(runtime, route, attempt, args):
            if route == 27529:
                official(attempt, route, "Failed - Simulation crashed", entry="Crashed")
                return 1
            official(attempt, route)
            return 0

        code, calls = self.execute(launch)
        self.assertEqual(code, 1)
        self.assertEqual(
            [call.args[1] for call in calls.call_args_list], [27529, 25975]
        )
        run = next(folder for folder in self.runs.iterdir() if folder.is_dir())
        prior = next((run / "attempts/27529").iterdir())
        failed = runner.read_json(prior / "outcome.json")
        self.assertEqual(failed["state"], "infrastructure_error")
        self.assertIsNone(failed["official_record"])
        self.assertIsNotNone(failed["official_artifact"])
        self.args.resume = run.name
        self.assertEqual(
            [call.args[1] for call in self.execute(launch)[1].call_args_list], [27529]
        )

    def test_official_result_and_sha_survive_partial_evidence_in_every_mode(self):
        def launch(runtime, route, attempt, args):
            official(attempt, route, "Failed - Agent got blocked")
            if runner.capture_options(args) != ("baseline", False):
                evidence = attempt / "phase6-evidence"
                evidence.mkdir()
                runner.write_json(evidence / "status.json", {"state": "partial"})
            return 1

        self.args.route = [27529]
        results = []
        for mode, reference in (("baseline", False), ("light", False), ("full", True)):
            self.args.evidence_mode, self.args.full_reference = mode, reference
            self.args.runs_dir = self.runs / mode
            self.assertEqual(self.execute(launch)[0], 0)
            run = next(path for path in self.args.runs_dir.iterdir() if path.is_dir())
            attempt = next((run / "attempts/27529").iterdir())
            result = runner.read_json(attempt / "outcome.json")
            self.assertEqual(result["state"], "driving_failed")
            plan = runner.read_json(run / "run.json")
            self.assertEqual("phase6_evidence" in plan, mode == "full" or reference)
            results.append((result["official_record"], result["official_artifact"]))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])

    def test_crash_before_local_finalization_recovers_official_score(self):
        with self.assertRaisesRegex(RuntimeError, "fixture crash"):
            self.execute(
                lambda root, route, attempt, args: self.crash_after_official(
                    route, attempt
                )
            )
        run = next(folder for folder in self.runs.iterdir() if folder.is_dir())
        self.args.resume = run.name
        code, calls = self.execute(
            lambda root, route, attempt, args: official(attempt, route) and 0
        )
        self.assertEqual(code, 0)
        self.assertEqual([call.args[1] for call in calls.call_args_list], [25975])
        scored = runner.read_json(
            next((run / "attempts/27529").iterdir()) / "outcome.json"
        )
        self.assertTrue(scored["recovered"])
        self.assertEqual(scored["state"], "completed")

    def test_dev10_full_sidecar_freezes_order_and_preserves_official_results(self):
        from phase6_export import check_producer, profile

        routes = [3514, 3255, 26405, 25381, 25378, 25424, 2091, 27494, 17569, 28198]
        self.args.set = "dev10"
        self.args.evidence_mode = "full"
        self.args.route_video = self.args.six_camera_evidence = True
        records = []
        for on in (False, True):
            self.args.level_c_observer = on
            self.args.runs_dir = self.runs / str(on)
            preview = runner.build_plan(
                self.args, self.manifest, self.routes, "dev10", routes
            )
            rc, launch = self.execute(
                lambda runtime, route, attempt, args: official(attempt, route) and 0
            )
            self.assertEqual(rc, 0)
            self.assertEqual([call.args[1] for call in launch.call_args_list], routes)
            saved = runner.read_json(next(self.args.runs_dir.glob("*/run.json")))
            self.assertEqual(
                preview,
                {
                    k: v
                    for k, v in saved.items()
                    if k not in {"run_id", "started_at", "phase6_runner"}
                },
            )
            self.assertEqual(saved["phase6_runner"], runner.current_runner_provenance())
            self.assertEqual("phase6_level_c_observer" in saved, on)
            self.assertEqual(profile(saved)["mode"], "full")
            check_producer(saved)
            outcomes = [
                runner.read_json(call.args[2] / "outcome.json")
                for call in launch.call_args_list
            ]
            self.assertTrue(
                all(outcome["state"] == "completed" for outcome in outcomes)
            )
            records.append([outcome["official_record"] for outcome in outcomes])
        self.assertEqual(records[0], records[1])
        for incomplete in ([3255], routes[:-1], routes[::-1]):
            with self.assertRaisesRegex(ValueError, "complete ordered Dev10"):
                runner.build_plan(
                    self.args, self.manifest, self.routes, "dev10", incomplete
                )
        updated = {**preview, "route_ids": routes[:-1]}
        with self.assertRaisesRegex(ValueError, "profile or route scope"):
            profile(updated)
        self.args.route_video = False
        with self.assertRaisesRegex(ValueError, "complete ordered Dev10"):
            runner.build_plan(self.args, self.manifest, self.routes, "dev10", routes)

    def test_crash_without_final_score_gets_a_distinct_attempt(self):
        def crash(runtime, route, attempt, args):
            official(attempt, route, progress=(0, 1))
            raise RuntimeError("fixture crash")

        self.args.route = [27529]
        with self.assertRaisesRegex(RuntimeError, "fixture crash"):
            self.execute(crash)
        run = next(folder for folder in self.runs.iterdir() if folder.is_dir())
        route = run / "attempts/27529"
        first = next(route.iterdir())
        source = first / "baseline/evaluation/checkpoint_endpoint.json"
        raw = source.read_bytes()
        self.args.resume = run.name
        with patch.object(runner, "attempt_active", return_value=True):
            with self.assertRaisesRegex(ValueError, "still references"):
                self.execute(crash)
        self.assertEqual(
            self.execute(
                lambda root, route, attempt, args: official(attempt, route) and 0
            )[0],
            0,
        )
        self.assertEqual(len(list(route.iterdir())), 2)
        self.assertEqual(
            runner.read_json(first / "outcome.json")["state"], "interrupted"
        )
        self.assertEqual(source.read_bytes(), raw)

    def test_official_route_mismatch_and_invalid_result(self):
        attempt = self.runtime
        official(attempt, 3514)
        self.assertEqual(
            runner.outcome(attempt, 3255, 0)["reason"], "unexpected_official_route"
        )
        official(attempt, 3514, "Failed - Agent crashed")
        self.assertEqual(
            runner.outcome(attempt, 3514, 0)["state"], "infrastructure_error"
        )

    def test_locked_server_rejects_parallel_worker(self):
        self.runs.mkdir(parents=True)
        lock = self.runtime / "CARLA/runs/.phase6-port-2100.lock"
        with runner.lock(lock):
            with self.assertRaisesRegex(ValueError, "lock is held"):
                self.execute(lambda *args: self.fail("Launcher must stay idle"))

    def test_resume_rejects_scope_changes(self):
        self.execute(lambda root, route, attempt, args: official(attempt, route) and 0)
        self.args.resume = next(
            folder for folder in self.runs.iterdir() if folder.is_dir()
        ).name
        self.args.route = [25975]
        with self.assertRaisesRegex(ValueError, "frozen run plan"):
            self.execute(lambda *args: self.fail("Launcher must stay idle"))

    def test_resume_detects_replaced_official_artifact(self):
        self.execute(lambda root, route, attempt, args: official(attempt, route) and 0)
        run = next(folder for folder in self.runs.iterdir() if folder.is_dir())
        original = next(
            (run / "attempts/27529").glob(
                "*/baseline/evaluation/checkpoint_endpoint.json"
            )
        )
        original.write_bytes(original.read_bytes() + b"\n")
        self.args.resume = run.name
        with self.assertRaisesRegex(ValueError, "Stored official artifact changed"):
            self.execute(lambda *args: self.fail("Launcher must stay idle"))

    @staticmethod
    def crash_after_official(route, attempt):
        official(attempt, route)
        raise RuntimeError("fixture crash")
