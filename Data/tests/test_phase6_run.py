"""Exercise the portable Phase 6 launcher's workspace and runtime boundaries."""

import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from phase6_ingest import PROJECT_ROOT


LAUNCHER = Path(__file__).resolve().parents[1] / "phase6_run.sh"
CHECKOUTS = (".phase6-data-w3", ".phase6-data-live-ingest", ".phase6-data-native-capture",
             ".phase6-data-video-tiers", ".phase6-data-native-diagnosis-review", ".phase6-data-reference-handoff")


class LauncherPathsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="phase6-launcher-", dir=PROJECT_ROOT)
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name)
        self.root = self.parent / "portable DATA project"
        self.outside = self.parent / "another project"
        self.outside.mkdir()
        self.checkout = self.install_checkout(self.root / CHECKOUTS[0])
        self.venv = self.root / "TFv6/.venv"
        self.entry = self.venv / "bin/python"
        self.entry.parent.mkdir(parents=True)
        python = self.venv / "test-python"
        python.write_text("""#!/usr/bin/env bash
printf '%s\\n' "$(pwd -P)" "$VIRTUAL_ENV" "$TMPDIR" "$HF_HOME" "$PY123D_DATA_ROOT" "${EVO_TEST_RAW:-}" "$@"
""")
        python.chmod(0o700)
        self.entry.symlink_to("../test-python")
        self.runtime = self.root / ".phase6-data-w3-transfer/runtime"

    def install_checkout(self, path):
        (path / "Data").mkdir(parents=True)
        shutil.copy2(LAUNCHER, path / "Data/phase6_run.sh")
        return path

    def launch(self, checkout=None, root=None, fixture=None):
        env = os.environ.copy()
        env.pop("EVO_TEST_RAW", None)
        env["EVO_PHASE6_DATA_ROOT"] = str(self.root if root is None else root)
        if fixture is not None:
            env["EVO_TEST_RAW"] = str(fixture)
        return subprocess.run(["bash", "Data/phase6_run.sh", "sample.py", "--test"], cwd=checkout or self.checkout,
                              env=env, capture_output=True, text=True, check=False)

    def rejected(self, result, message):
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_allowed_worktrees_are_relocatable(self):
        fixture = self.root / "data with spaces"
        fixture.mkdir()
        for name in CHECKOUTS:
            with self.subTest(checkout=name):
                checkout = self.checkout if name == self.checkout.name else self.install_checkout(self.root / name)
                run = self.launch(checkout, fixture=fixture)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout.splitlines(), [
                    str(checkout), str(self.venv), str(self.runtime / "tmp"), str(self.runtime / "cache/huggingface"),
                    str(self.root / "Lead_Data"), str(fixture), "-B", "sample.py", "--test",
                ])

    def test_root_and_checkout_must_be_direct_and_authorized(self):
        alias = self.parent / "root-alias"
        alias.symlink_to(self.root, target_is_directory=True)
        for supplied in ("", self.root.name, str(self.root) + "/", "/", alias):
            with self.subTest(root=supplied):
                self.rejected(self.launch(root=supplied), "Set EVO_PHASE6_DATA_ROOT")
        unrelated = self.install_checkout(self.root / "not-a-phase6-checkout")
        external = self.install_checkout(self.outside / CHECKOUTS[1])
        for checkout in (unrelated, external, self.install_checkout(self.root / "nested" / CHECKOUTS[2])):
            with self.subTest(checkout=checkout):
                self.rejected(self.launch(checkout=checkout), "outside its approved DATA workspace")
        alias_checkout = self.root / CHECKOUTS[1]
        alias_checkout.symlink_to(external, target_is_directory=True)
        env = {**os.environ, "EVO_PHASE6_DATA_ROOT": str(self.root)}
        run = subprocess.run(["bash", str(alias_checkout / "Data/phase6_run.sh")], cwd=self.root,
                             env=env, capture_output=True, text=True, check=False)
        self.rejected(run, "Use a direct Phase 6 launcher path")
        self.assertFalse(self.runtime.exists())

    def test_fixture_paths_cannot_point_outside_or_use_aliases(self):
        escape = self.root / "escape"
        escape.symlink_to(self.outside, target_is_directory=True)
        self.rejected(self.launch(fixture=self.outside), "Path outside the approved DATA project")
        self.rejected(self.launch(fixture=escape), "Path outside the approved DATA project")
        self.rejected(self.launch(fixture=self.venv / ".."), "Use a direct DATA project path")
        self.rejected(self.launch(fixture=self.root / "absent"), "Missing regression input")
        self.assertFalse(self.runtime.exists())

    def test_runtime_and_interpreter_symlinks_cannot_escape(self):
        self.runtime.mkdir(parents=True)
        cache = self.runtime / "cache"
        cache.symlink_to(self.outside, target_is_directory=True)
        self.rejected(self.launch(), "Path outside the approved DATA project")
        self.assertEqual(list(self.outside.iterdir()), [])
        cache.unlink()
        other_python = self.outside / "python"
        shutil.copy2(self.entry.resolve(), other_python)
        self.entry.unlink()
        self.entry.symlink_to(other_python)
        self.rejected(self.launch(), "Path outside the approved DATA project")
        self.assertFalse(cache.exists())
