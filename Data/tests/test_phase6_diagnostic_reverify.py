"""Recompute received reports with frozen SIM bytes and exercise real exclusions."""

from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from phase6_diagnostic_reverify import (
    CARLA_SCHEMA, check_actual_report, frozen_report, require_actual_capture, verifier_provenance, verify_actual, verify_cpu,
)
from phase6_frozen_sim import DIAGNOSTIC_ARCHIVE, DIAGNOSTIC_VERIFIER_COMMIT, allowlisted_producer, checked_archive
from phase6_ingest import Conflict, PROJECT_ROOT, TRANSFER_ROOT
from phase6_live import snapshot, write_json
from phase6_native_capture import CAPTURE_ROOT, NativeCaptureStore
from phase6_native_diagnostics import ARCHIVE_NAME, EVENT, KNOWN, REFERENCE, REPORTED_CASE_DIR, read_diagnostic, stage
from phase6_native_infra import NativeInfraStore, stored_ids

RUN = "98628ac9d4b856b19e4322502790735b"
ATTEMPT = "000001-00000000000000000000000000000001"
BATCH = "aa18f4a3572a484bbd5fa5b64c0a0de7"
INFRA = TRANSFER_ROOT / "live-pilot" / "native-infra" / BATCH
INFRA_SEALS = {
    27529: "24ffe5cd4efa1df0fd5f51d749456dd8c1f073060c3e38b377408cfe3e117680",
    25975: "5f19c05c47f624e8ac74ae4dce49b726047cfd83caaa3aaabf2ee139538843d7",
}


@unittest.skipUnless(DIAGNOSTIC_ARCHIVE.is_file() and (REFERENCE / ARCHIVE_NAME).is_file(), "requires the pinned Manager transfers")
class DiagnosticReverifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stores = {}
        cpu = CAPTURE_ROOT / "cpu"
        cpu.mkdir(parents=True, exist_ok=True)
        for name in KNOWN:
            local = TemporaryDirectory(dir=cpu, prefix="reverify-")
            cls.addClassCleanup(local.cleanup)
            store = NativeCaptureStore(Path(local.name))
            stage(name, store)
            cls.stores[name] = store

    def cpu_input(self, project, name):
        store = self.stores[name]
        seal, _, source = store.read(RUN, ATTEMPT, KNOWN[name][0])
        doc = read_diagnostic(store, seal, source)
        original = project / "sealed"
        original.mkdir()
        snapshot(seal.files, source, original)
        case = project / REPORTED_CASE_DIR / f"case-{name}" / "case.json"
        case.parent.mkdir(parents=True)
        write_json(case, doc.case_raw)
        report = project / "diagnosis.json"
        write_json(report, doc.raw)
        return original, case, report

    def test_source_inventory_and_analysis_revision_stay_separate_from_capture_producer(self):
        info = verifier_provenance()
        self.assertEqual(info["commit"], DIAGNOSTIC_VERIFIER_COMMIT)
        self.assertEqual(info["git_files_verified"], 30)
        self.assertEqual(info["unchanged_capture_files"], 21)
        self.assertTrue(Path(info["python_executable"]).is_relative_to(PROJECT_ROOT))
        with self.assertRaisesRegex(ValueError, "unapproved SIM Producer commit"):
            allowlisted_producer(DIAGNOSTIC_VERIFIER_COMMIT)

    def test_changed_diagnostic_archive_is_rejected_before_extraction(self):
        with TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="reverify-seal-") as local:
            archive = Path(local) / DIAGNOSTIC_ARCHIVE.name
            raw = DIAGNOSTIC_ARCHIVE.read_bytes()
            write_json(archive, raw[:-1] + bytes([raw[-1] ^ 1]))
            with patch("phase6_frozen_sim.DIAGNOSTIC_ARCHIVE", archive):
                with self.assertRaisesRegex(ValueError, "wrong frozen SIM source archive SHA-256"):
                    with checked_archive(DIAGNOSTIC_VERIFIER_COMMIT):
                        self.fail("changed diagnostic verifier archive was admitted")

    def test_all_three_recompute_to_original_report_bytes(self):
        for name, (manifest, case, report) in KNOWN.items():
            with self.subTest(case=name):
                result = verify_cpu(self.stores[name], RUN, ATTEMPT, name)
                self.assertTrue(result["byte_equivalent"])
                self.assertEqual((result["input_manifest_sha256"], result["case_sha256"], result["report_sha256"]),
                                 (manifest, case, report))
                self.assertEqual((result["event_id"], result["world_frame"]), (EVENT, 102))
                self.assertEqual(result["source_kind"], "cpu_contract_fixture")
        with self.assertRaises(Conflict):
            verify_cpu(self.stores["conflict"], RUN, ATTEMPT, "multiple")

    def test_frozen_cli_rejects_seal_event_frame_and_two_kinds_of_report_changes(self):
        scratch = TRANSFER_ROOT / "runtime/tmp"
        with TemporaryDirectory(dir=scratch, prefix="reverify-negative-") as local:
            project = Path(local)
            manifest, case_sha, report_sha = KNOWN["multiple"]
            original, case, report = self.cpu_input(project, "multiple")
            alternate = self.stores["normal-yield"]
            alt_seal, _, alt_folder = alternate.read(RUN, ATTEMPT, KNOWN["normal-yield"][0])
            alt_doc = read_diagnostic(alternate, alt_seal, alt_folder)
            alt_report = project / "alternate-report.json"
            write_json(alt_report, alt_doc.raw)
            tampered = project / "changed-report.json"
            changed = report.read_bytes() + b"\n"
            write_json(tampered, changed)
            digest = sha256(changed).hexdigest()
            cases = (
                ("other seal", KNOWN["normal-yield"][0], EVENT, 102, report, report_sha, "manifest SHA-256"),
                ("other event", manifest, "off:another-event", 102, report, report_sha, "CPU case provenance"),
                ("other frame in same Attempt", manifest, EVENT, 101, report, report_sha, "differs from the rule result"),
                ("wrong report SHA", manifest, EVENT, 102, tampered, report_sha, "diagnosis SHA-256 mismatch"),
                ("changed bytes with matching SHA", manifest, EVENT, 102, tampered, digest, "differs from the rule result"),
                ("different report with valid SHA", manifest, EVENT, 102, alt_report, alt_doc.sha, "differs from the rule result"),
            )
            for name, source, event, frame, output, output_sha, error in cases:
                with self.subTest(case=name), self.assertRaisesRegex(ValueError, error):
                    frozen_report(project, original, source, event, frame, output, output_sha, cpu_case=(case, case_sha))
            with self.assertRaisesRegex(ValueError, "CPU fixture|CPU contract"):
                frozen_report(project, original, manifest, EVENT, 102, report, report_sha)
            symlink = project / "link.json"
            symlink.symlink_to(report)
            with self.assertRaisesRegex(ValueError, "diagnostic input is a symlink"):
                frozen_report(project, original, manifest, EVENT, 102, symlink, report_sha, cpu_case=(case, case_sha))
            self.assertEqual(sha256(report.read_bytes()).hexdigest(), report_sha)

    def test_actual_adapter_does_not_accept_cpu_store_or_cpu_report_provenance(self):
        store = self.stores["multiple"]
        seal, _, folder = store.read(RUN, ATTEMPT, KNOWN["multiple"][0])
        cpu_report = read_diagnostic(store, seal, folder)
        with self.assertRaisesRegex(ValueError, "isolated native CARLA store"):
            verify_actual(store, RUN, ATTEMPT, seal.digest, EVENT, 102, folder / "not-used.json", cpu_report.sha)
        with self.assertRaisesRegex(ValueError, "cannot use CPU inputs"):
            check_actual_report(cpu_report.document | {"schema": CARLA_SCHEMA}, seal, EVENT, 102)

    @unittest.skipUnless(os.environ.get("EVO_TEST_SIM_INFRA") and INFRA.is_dir(), "requires both received Set A infrastructure errors")
    def test_both_actual_infrastructure_attempts_are_excluded_before_diagnosis(self):
        store = NativeInfraStore(INFRA)
        reports = self.stores["multiple"].root / "diagnostic-cpu" / KNOWN["multiple"][0] / "diagnosis.json"
        routes = set()
        for run, attempt in stored_ids(INFRA / "sealed"):
            seal, receipt, folder = store.read(run, attempt)
            route = seal.scope["route_id"]
            if route not in INFRA_SEALS:
                continue
            routes.add(route)
            self.assertEqual(seal.digest, INFRA_SEALS[route])
            with self.subTest(route=route), self.assertRaisesRegex(ValueError, "infrastructure-only Attempt"):
                require_actual_capture(seal, receipt)
            with self.subTest(route=route), self.assertRaisesRegex(ValueError, "infrastructure-only Attempt"):
                frozen_report(PROJECT_ROOT, folder, seal.digest, EVENT, 102, reports, KNOWN["multiple"][2])
            self.assertEqual(sha256((folder / "manifest.json").read_bytes()).hexdigest(), INFRA_SEALS[route])
            self.assertEqual(set(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()),
                             {"manifest.json", "run.json", "attempt.json", "outcome.json"})
        self.assertEqual(routes, set(INFRA_SEALS))
