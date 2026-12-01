"""CPU contract checks for independent exact-revision native capture attestation."""

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from subprocess import CompletedProcess
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from phase6_frozen_sim import (
    DEV10_COMMIT, PRODUCER_COMMIT, SOURCES, STOP_COMMIT, TIERS_COMMIT, checked_archive, dev10_plan, frozen_file_digests,
    verify_capture,
)
from phase6_ingest import PROJECT_ROOT, TRANSFER_ROOT
from phase6_live import CARLA, TEST
from phase6_native_infra import NativeSeal
from phase6_native_capture import DEV10_STORE, check_dev10_batch, require_storage_scope
from phase6_producer_attestation import (
    BASELINE, DEV10_PROFILE, EVIDENCE, LEVEL_C_KEY, LOCK_SCHEMA, OBSERVER, PROBE, RUNNER_KEY, TIERS, bind_producer, run_sources,
)
from phase6_sim_export_check import BUNDLE

BATCH = "batch-contract-test"
LIGHT = {"mode": "light", "full_reference": False}
FULL = {"mode": "full", "full_reference": True, "video_tiers": {"route_video": True, "six_camera_evidence": True}}
HEX = "0" * 64
RUNNER_COMMIT = "c4" * 20
RUNNER_FILES = ("CARLA/tools/phase6_eval.py", "CARLA/tools/phase6_frozen_inputs.py")


def serialized(doc):
    return json.dumps(doc, sort_keys=True).encode()


class ProducerAttestationTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="producer-binding-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.run_path = self.root / "run.json"
        self.lock_path = self.root / "producer-lock.json"

    def plan(self, producer, profile):
        digests = frozen_file_digests(producer)
        value = {
            "run_id": BATCH, "data_role": "evaluation_only", "baseline_sha256": digests[BASELINE],
            "probe_sha256": digests[PROBE + "sitecustomize.py"],
        }
        if profile["mode"] != "baseline" or profile["full_reference"] or profile.get("video_tiers"):
            value["phase6_observer"] = {"schema": "phase6/v0.1", **{k: digests[PROBE + file] for k, file in OBSERVER.items()}}
        if profile["mode"] == "full" or profile["full_reference"]:
            value["phase6_evidence"] = {**{k: profile[k] for k in ("mode", "full_reference")},
                                        "sources": {name: digests[PROBE + name] for name in EVIDENCE}}
        if profile.get("video_tiers"):
            value["phase6_video_tiers"] = {"mode": profile["mode"], **profile["video_tiers"],
                                           "sources": {name: digests[PROBE + name] for name in TIERS}}
        return value

    def make_seal(self, plan, profile, *, route=27529, attempt="attempt-test"):
        # A minimal attestation input. No native capture bundle or CARLA result is created.
        run = serialized(plan)
        self.run_path.write_bytes(run)
        meta = {"source_kind": CARLA, "profile": profile, "payload_bytes": len(run),
                "files": {"run.json": {"bytes": len(run), "sha256": sha256(run).hexdigest()}},
                "evaluation_batch_id": BATCH, "evaluation_run_id": "scope-test", "attempt_id": attempt, "route_id": route}
        if "video_tiers" in profile:
            meta["video_tiers"] = {}
        raw = serialized(meta)
        return NativeSeal(meta, raw, sha256(raw).hexdigest())

    def lock(self, seal, producer, plan):
        return {"schema": LOCK_SCHEMA, "producer_commit": producer, "source_kind": CARLA, "bundle_type": BUNDLE,
                "manifest_sha256": seal.digest, "bundle_bytes": seal.size, "run_sha256": seal.files["run.json"]["sha256"],
                **seal.scope, "run_sources": run_sources(plan, seal.meta["profile"])}

    def bind(self, seal, lock, expected=None):
        raw = serialized(lock)
        self.lock_path.write_bytes(raw)
        return bind_producer(seal, self.root, lock_path=self.lock_path, lock_sha=expected or sha256(raw).hexdigest())

    @contextmanager
    def runner_archive(self, *, missing=None, archive_head=RUNNER_COMMIT):
        members = {name: f"CPU-only provenance test member {name}\n".encode()
                   for name in (BASELINE, PROBE + "sitecustomize.py", *(PROBE + name for name in OBSERVER.values()), *RUNNER_FILES)}
        members["CARLA/tools/phase6_export.py"] = b'import json, sys\nprint(json.dumps({"argv": sys.argv[1:]}))\n'
        inventory = members.keys() - {missing}
        archive = self.root / "runner-cpu-fixture.tar"
        with tarfile.open(archive, "w", format=tarfile.PAX_FORMAT, pax_headers={"comment": archive_head}) as writer:
            for name in sorted(inventory):
                member = tarfile.TarInfo(name)
                member.size = len(members[name])
                writer.addfile(member, BytesIO(members[name]))
        pin = (archive, archive.stat().st_size, sha256(archive.read_bytes()).hexdigest(), inventory, set())
        runner = {"schema": "phase6-evaluation-runner/v1", "commit": RUNNER_COMMIT,
                  "sources": {name: sha256(members[name]).hexdigest() for name in RUNNER_FILES}}
        with patch.dict(SOURCES, {RUNNER_COMMIT: pin}):
            frozen_file_digests.cache_clear()
            try:
                yield runner
            finally:
                frozen_file_digests.cache_clear()

    def test_runner_lock_binds_the_whole_group_to_a_frozen_cpu_archive(self):
        with self.runner_archive() as runner:
            legacy = self.plan(RUNNER_COMMIT, LIGHT)
            seal = self.make_seal({**legacy, RUNNER_KEY: runner}, LIGHT)
            lock = self.lock(seal, RUNNER_COMMIT, legacy)
            lock["run_sources"][RUNNER_KEY] = deepcopy(runner)
            self.assertEqual(self.bind(seal, lock), (RUNNER_COMMIT, serialized(lock)))
            cpu_meta = {**seal.meta, "source_kind": TEST}
            cpu_raw = serialized(cpu_meta)
            cpu = NativeSeal(cpu_meta, cpu_raw, sha256(cpu_raw).hexdigest())
            with self.assertRaisesRegex(ValueError, "CPU contract capture cannot carry a real Producer lock"):
                self.bind(cpu, lock)

    def test_runner_capable_archive_prevents_a_legacy_lock_downgrade(self):
        with self.runner_archive():
            plan = self.plan(RUNNER_COMMIT, LIGHT)
            seal = self.make_seal(plan, LIGHT)
            lock = self.lock(seal, RUNNER_COMMIT, plan)
            self.assertNotIn(RUNNER_KEY, lock["run_sources"])
            with self.assertRaisesRegex(ValueError, "Run lacks required runner attestation"):
                self.bind(seal, lock)

    def test_verifier_receives_the_bound_runner_commit_only_for_actual_capture(self):
        with self.runner_archive() as runner:
            plan = {**self.plan(RUNNER_COMMIT, LIGHT), RUNNER_KEY: runner}
            seal = self.make_seal(plan, LIGHT)
            producer, lock = self.bind(seal, self.lock(seal, RUNNER_COMMIT, plan))
            common = ["verify", "--bundle", str(self.root), "--expected-sha256", seal.digest]
            actual = verify_capture(self.root, seal.digest, self.root, fixture=False, producer=producer,
                                    producer_lock_verified=lock is not None)
            self.assertEqual(actual["argv"][2:], [*common, "--expected-runner-commit", producer])
            fixture = verify_capture(self.root, seal.digest, self.root, fixture=True, producer=producer)
            self.assertEqual(fixture["argv"][2:], [*common, "--allow-fixture"])
            with self.assertRaisesRegex(ValueError, "verified SIM Producer lock"):
                verify_capture(self.root, seal.digest, self.root, fixture=False, producer=producer)

    def test_verifier_preserves_all_registered_archive_commands(self):
        common = ["--project-root", str(PROJECT_ROOT), "verify", "--bundle", str(self.root), "--expected-sha256", HEX]
        with patch("phase6_frozen_sim.subprocess.run", return_value=CompletedProcess([], 0, b"{}", b"")) as invoke:
            for producer in (PRODUCER_COMMIT, TIERS_COMMIT, STOP_COMMIT, DEV10_COMMIT):
                for fixture in (False, True):
                    with self.subTest(producer=producer, fixture=fixture):
                        verify_capture(self.root, HEX, self.root, fixture=fixture, producer=producer,
                                       producer_lock_verified=not fixture)
                        self.assertEqual(invoke.call_args.args[0][5:], [*common, *(["--allow-fixture"] if fixture else [])])

    def test_runner_rejects_commit_mismatch_and_unregistered_producer(self):
        legacy = self.plan(STOP_COMMIT, LIGHT)
        runner = {"schema": "phase6-evaluation-runner/v1", "commit": RUNNER_COMMIT,
                  "sources": dict.fromkeys(RUNNER_FILES, HEX)}
        plan = {**legacy, RUNNER_KEY: runner}
        seal = self.make_seal(plan, LIGHT)
        with self.assertRaisesRegex(ValueError, "runner Git HEAD differs"):
            self.bind(seal, self.lock(seal, STOP_COMMIT, plan))
        with self.assertRaisesRegex(ValueError, "unapproved SIM Producer commit"):
            self.bind(seal, self.lock(seal, RUNNER_COMMIT, plan))
        plan[RUNNER_KEY] = {**runner, "commit": STOP_COMMIT}
        seal = self.make_seal(plan, LIGHT)
        with self.assertRaisesRegex(ValueError, "archive lacks required runner sources"):
            self.bind(seal, self.lock(seal, STOP_COMMIT, plan))

    def test_runner_requires_exact_run_schema_commit_and_source_inventory(self):
        legacy = self.plan(STOP_COMMIT, LIGHT)
        sources = dict.fromkeys(RUNNER_FILES, HEX)
        runner = {"schema": "phase6-evaluation-runner/v1", "commit": STOP_COMMIT, "sources": sources}
        mutations = (
            (None, "runner attestation"),
            ({"commit": STOP_COMMIT, "sources": sources}, "runner attestation"),
            ({**runner, "extra": False}, "runner attestation"),
            ({**runner, "schema": "phase6-evaluation-runner/v2"}, "runner attestation"),
            ({**runner, "commit": STOP_COMMIT[:39]}, "runner Git HEAD"),
            ({**runner, "commit": STOP_COMMIT.upper()}, "runner Git HEAD"),
            ({**runner, "commit": [STOP_COMMIT]}, "runner Git HEAD"),
            ({**runner, "sources": {RUNNER_FILES[0]: HEX}}, "runner source inventory"),
            ({**runner, "sources": {**sources, BASELINE: HEX}}, "runner source inventory"),
            ({**runner, "sources": {**sources, RUNNER_FILES[0]: "F" * 64}}, "invalid SHA-256"),
            ({**runner, "sources": {**sources, RUNNER_FILES[1]: HEX[:63]}}, "invalid SHA-256"),
        )
        for group, error in mutations:
            with self.subTest(group=group), self.assertRaisesRegex(ValueError, error):
                run_sources({**legacy, RUNNER_KEY: group}, LIGHT)

    def test_runner_rejects_stale_lock_and_each_incorrect_frozen_file_hash(self):
        with self.runner_archive() as runner:
            legacy = self.plan(RUNNER_COMMIT, LIGHT)
            plan = {**legacy, RUNNER_KEY: runner}
            seal = self.make_seal(plan, LIGHT)
            lock = self.lock(seal, RUNNER_COMMIT, plan)
            for group in (None, runner["sources"], {**runner, "unregistered": True}, {**runner, "commit": STOP_COMMIT}):
                bad = deepcopy(lock)
                if group is None:
                    del bad["run_sources"][RUNNER_KEY]
                else:
                    bad["run_sources"][RUNNER_KEY] = group
                with self.subTest(group=group), self.assertRaisesRegex(ValueError, "Run sources differ from its Producer lock"):
                    self.bind(seal, bad)
            for name in RUNNER_FILES:
                bad = deepcopy(plan)
                bad[RUNNER_KEY]["sources"][name] = legacy["baseline_sha256"]
                changed = self.make_seal(bad, LIGHT)
                with self.subTest(file=name), self.assertRaisesRegex(ValueError, "runner sources differ from the attested SIM Producer archive"):
                    self.bind(changed, self.lock(changed, RUNNER_COMMIT, bad))

    def test_runner_requires_both_members_and_a_matching_git_head_in_the_archive(self):
        with self.runner_archive(missing=RUNNER_FILES[1]) as runner:
            plan = {**self.plan(RUNNER_COMMIT, LIGHT), RUNNER_KEY: runner}
            seal = self.make_seal(plan, LIGHT)
            with self.assertRaisesRegex(ValueError, "archive lacks required runner sources"):
                self.bind(seal, self.lock(seal, RUNNER_COMMIT, plan))
        with self.runner_archive(archive_head=STOP_COMMIT) as runner:
            plan = {**self.plan(STOP_COMMIT, LIGHT), RUNNER_KEY: runner}
            seal = self.make_seal(plan, LIGHT)
            with self.assertRaisesRegex(ValueError, "archive Git HEAD disagrees"):
                self.bind(seal, self.lock(seal, RUNNER_COMMIT, plan))

    def test_legacy_v2_lock_forbids_runner_inventory_absent_from_the_run(self):
        plan = self.plan(PRODUCER_COMMIT, LIGHT)
        seal = self.make_seal(plan, LIGHT)
        lock = self.lock(seal, PRODUCER_COMMIT, plan)
        self.assertNotIn(RUNNER_KEY, lock["run_sources"])
        self.assertEqual(self.bind(seal, lock), (PRODUCER_COMMIT, serialized(lock)))
        lock["run_sources"][RUNNER_KEY] = {"schema": "phase6-evaluation-runner/v1", "commit": PRODUCER_COMMIT,
                                            "sources": dict.fromkeys(RUNNER_FILES, HEX)}
        with self.assertRaisesRegex(ValueError, "Run sources differ from its Producer lock"):
            self.bind(seal, lock)

    def test_one_frozen_commit_across_recording_modes(self):
        route_only = {"mode": "baseline", "full_reference": False,
                      "video_tiers": {"route_video": True, "six_camera_evidence": False}}
        full_without_tiers = {"mode": "full", "full_reference": True}
        cases = ((PRODUCER_COMMIT, LIGHT), (TIERS_COMMIT, LIGHT), (TIERS_COMMIT, FULL), (TIERS_COMMIT, route_only),
                 (STOP_COMMIT, LIGHT), (STOP_COMMIT, full_without_tiers), (STOP_COMMIT, FULL), (STOP_COMMIT, route_only))
        for producer, profile in cases:
            with self.subTest(producer=producer, profile=profile):
                plan = self.plan(producer, profile)
                seal = self.make_seal(plan, profile)
                lock = self.lock(seal, producer, plan)
                self.assertEqual(self.bind(seal, lock), (producer, serialized(lock)))

    def test_rejects_cross_revision_even_when_a669_accepts_legacy_sources(self):
        for actual in (PRODUCER_COMMIT, TIERS_COMMIT, STOP_COMMIT):
            plan = self.plan(actual, LIGHT)
            seal = self.make_seal(plan, LIGHT)
            for claimed in {PRODUCER_COMMIT, TIERS_COMMIT, STOP_COMMIT} - {actual}:
                with self.subTest(actual=actual, claimed=claimed), self.assertRaisesRegex(ValueError, "telemetry producer differs"):
                    self.bind(seal, self.lock(seal, claimed, plan))

    def test_baseline_source_overlap_uses_the_exact_lock_and_archive_head(self):
        baseline = {"mode": "baseline", "full_reference": False}
        plan = self.plan(PRODUCER_COMMIT, baseline)
        seal = self.make_seal(plan, baseline)
        with self.assertRaisesRegex(ValueError, "independently attested Producer lock"):
            bind_producer(seal, self.root)
        for commit in (PRODUCER_COMMIT, TIERS_COMMIT, STOP_COMMIT):
            with self.subTest(commit=commit):
                self.assertEqual(self.plan(commit, baseline), plan)
                self.assertEqual(self.bind(seal, self.lock(seal, commit, plan))[0], commit)
        with patch.dict(SOURCES, {STOP_COMMIT: SOURCES[TIERS_COMMIT]}), self.assertRaisesRegex(ValueError, "Git HEAD disagrees"):
            with checked_archive(STOP_COMMIT):
                self.fail("a reconsidered archive pin must still match its stated Git HEAD")

    def test_dev10_lock_adds_only_the_pinned_level_c_source_object(self):
        plan = {**dev10_plan(), "run_id": BATCH}
        capture = self.make_seal(plan, DEV10_PROFILE, route=3514, attempt="000001-" + "a" * 32)
        lock = self.lock(capture, DEV10_COMMIT, plan)
        self.assertEqual(self.bind(capture, lock)[0], DEV10_COMMIT)
        self.assertEqual(set(lock["run_sources"]), set(run_sources(self.plan(STOP_COMMIT, LIGHT), LIGHT)) | {LEVEL_C_KEY})
        self.assertEqual(lock["run_sources"][LEVEL_C_KEY], plan[LEVEL_C_KEY]["sources"])
        for mutation in (None, {**lock["run_sources"][LEVEL_C_KEY], "phase6_level_c_runtime.py": HEX}):
            bad = deepcopy(lock)
            if mutation is None:
                del bad["run_sources"][LEVEL_C_KEY]
            else:
                bad["run_sources"][LEVEL_C_KEY] = mutation
            with self.assertRaisesRegex(ValueError, "Run sources differ"):
                self.bind(capture, bad)
        with self.assertRaisesRegex(ValueError, "Producer and Level C role"):
            self.bind(capture, {**lock, "producer_commit": STOP_COMMIT})

    def test_dev10_plan_role_scope_and_first_attempt_are_required(self):
        plan = {**dev10_plan(), "run_id": BATCH}
        for changed in ({"route_ids": [3514]}, {"route_ids": list(reversed(plan["route_ids"]))},
                        {"phase6_level_c_observer": {**plan[LEVEL_C_KEY], "role": "technical_validation_only"}}):
            with self.assertRaisesRegex(ValueError, "pinned first Dev10|invalid Dev10 Level C"):
                run_sources({**plan, **changed}, DEV10_PROFILE)
        with self.assertRaisesRegex(ValueError, "recording profile"):
            run_sources({**plan, "phase6_evidence": {**plan["phase6_evidence"], "full_reference": True}}, FULL)
        wrong = self.make_seal(plan, DEV10_PROFILE, route=3514, attempt="000002-" + "b" * 32)
        with self.assertRaisesRegex(ValueError, "only real first"):
            require_storage_scope(DEV10_STORE, wrong, DEV10_COMMIT)
        correct = self.make_seal(plan, DEV10_PROFILE, route=3514, attempt="000001-" + "b" * 32)
        require_storage_scope(DEV10_STORE, correct, DEV10_COMMIT)
        for root, commit in ((DEV10_STORE, STOP_COMMIT), (DEV10_STORE.with_name("wave3-pilot"), DEV10_COMMIT)):
            with self.assertRaisesRegex(ValueError, "requires its dedicated store"):
                require_storage_scope(root, correct, commit)
        first = {**correct.scope, "route_id": 3255, "run_sha256": correct.files["run.json"]["sha256"]}
        check_dev10_batch([first], correct)
        with self.assertRaisesRegex(ValueError, "single original Batch Run"):
            check_dev10_batch([{**first, "run_sha256": HEX}], correct)
        with self.assertRaisesRegex(ValueError, "different physical Attempt"):
            check_dev10_batch([{**first, "route_id": 3514}], correct)

    def test_stop_archive_rejects_changed_bytes_before_extracting(self):
        source, size, expected, files, directories = SOURCES[STOP_COMMIT]
        copy = self.root / "archive.tar"
        raw = bytearray(source.read_bytes())
        raw[-1] ^= 1
        copy.write_bytes(raw)
        with patch.dict(SOURCES, {STOP_COMMIT: (copy, size, expected, files, directories)}):
            with self.assertRaisesRegex(ValueError, "wrong frozen SIM source archive SHA-256"):
                with checked_archive(STOP_COMMIT):
                    self.fail("archive with altered bytes was accepted")

    def test_rejects_lock_digest_and_every_scope_mismatch(self):
        plan = self.plan(TIERS_COMMIT, LIGHT)
        seal = self.make_seal(plan, LIGHT)
        lock = self.lock(seal, TIERS_COMMIT, plan)
        with self.assertRaisesRegex(ValueError, "Producer lock SHA mismatch"):
            self.bind(seal, lock, HEX)
        for key, value in (("source_kind", TEST), ("manifest_sha256", HEX), ("run_sha256", HEX), ("bundle_bytes", 23),
                           ("evaluation_batch_id", "other"), ("evaluation_run_id", "other"), ("attempt_id", "other"), ("route_id", 25975)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "does not bind this capture"):
                self.bind(seal, {**lock, key: value})
        for commit in ("a669be49", "f" * 40, None, []):
            with self.subTest(commit=commit), self.assertRaisesRegex(ValueError, "unapproved SIM Producer commit"):
                self.bind(seal, {**lock, "producer_commit": commit})
        altered = deepcopy(lock)
        altered["run_sources"]["phase6_observer"]["hooks_sha256"] = HEX
        with self.assertRaisesRegex(ValueError, "original Run sources differ from its Producer lock"):
            self.bind(seal, altered)
        self.run_path.write_bytes(self.run_path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "run.json size mismatch"):
            self.bind(seal, lock)

    def test_rejects_each_frozen_code_group_and_run_provenance(self):
        for group, key in ((None, "baseline_sha256"), (None, "probe_sha256"), ("phase6_observer", "records_sha256"),
                           ("phase6_evidence", "phase6_live.py"), ("phase6_video_tiers", "phase6_tier_context.py")):
            plan = self.plan(STOP_COMMIT, FULL)
            if group is None:
                plan[key] = HEX
            elif group == "phase6_observer":
                plan[group][key] = HEX
            else:
                plan[group]["sources"][key] = HEX
            seal = self.make_seal(plan, FULL)
            with self.subTest(group=group, key=key), self.assertRaisesRegex(ValueError, "differs from|differ from"):
                self.bind(seal, self.lock(seal, STOP_COMMIT, plan))
        plan = {**self.plan(TIERS_COMMIT, LIGHT), "source_kind": TEST}
        seal = self.make_seal(plan, LIGHT)
        with self.assertRaisesRegex(ValueError, "Run provenance"):
            self.bind(seal, self.lock(seal, TIERS_COMMIT, plan))

    def test_wrong_original_run_bytes_and_missing_requested_sources(self):
        plan = self.plan(TIERS_COMMIT, LIGHT)
        seal = self.make_seal(plan, LIGHT)
        lock = self.lock(seal, TIERS_COMMIT, plan)
        self.run_path.write_bytes(self.run_path.read_bytes().replace(b"batch-contract-test", b"fake1-contract-test"))
        with self.assertRaisesRegex(ValueError, "original Run digest differs"):
            self.bind(seal, lock)
        with self.assertRaisesRegex(ValueError, "recording configuration disagrees"):
            run_sources({}, LIGHT)
