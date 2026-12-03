"""Keep the offline terminal-event check separate from SIM execution provenance."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from phase6_frozen_sim import (
    D010_OFFLINE_COMMIT, D010_OFFLINE_LEDGER_SHA, D010_OFFLINE_PATCH_SHA, D010_OFFLINE_SEALS, D011_OFFLINE_SEAL,
    DEV10_COMMIT, DEV10_TERMINAL_SEAL, DEV10_TERMINAL_VERIFIER, STOP_COMMIT,
    TIERS_COMMIT, allowlisted_producer, offline_capture_verifier, verify_capture,
)
from phase6_ingest import TRANSFER_ROOT


class D010OfflineVerifierTests(unittest.TestCase):
    def test_offline_verifier_is_only_bound_to_approved_actual_seals(self):
        expected = {"commit": D010_OFFLINE_COMMIT, "patch_sha256": D010_OFFLINE_PATCH_SHA,
                    "delivery_ledger_sha256": D010_OFFLINE_LEDGER_SHA}
        self.assertNotIn(D011_OFFLINE_SEAL, D010_OFFLINE_SEALS)
        for seal in D010_OFFLINE_SEALS | {D011_OFFLINE_SEAL}:
            self.assertEqual(offline_capture_verifier(seal, STOP_COMMIT, fixture=False), expected)
            self.assertIsNone(offline_capture_verifier(seal, STOP_COMMIT, fixture=True))
            self.assertIsNone(offline_capture_verifier(seal, TIERS_COMMIT, fixture=False))
        self.assertIsNone(offline_capture_verifier("f" * 64, STOP_COMMIT, fixture=False))
        with self.assertRaisesRegex(ValueError, "unapproved SIM Producer commit"):
            allowlisted_producer(D010_OFFLINE_COMMIT)

    def test_explicit_offline_override_cannot_validate_another_seal(self):
        override = offline_capture_verifier(next(iter(D010_OFFLINE_SEALS)), STOP_COMMIT, fixture=False)
        with TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="d010-offline-") as tmp:
            scratch = Path(tmp)
            with patch("phase6_frozen_sim.install_d010_offline_verifier") as install:
                with self.assertRaisesRegex(ValueError, "outside its approved seal scope"):
                    verify_capture(scratch, "f" * 64, scratch, fixture=False, producer=STOP_COMMIT, offline_verifier=override)
                install.assert_not_called()

    def test_dev10_terminal_verifier_does_not_expand_runtime_or_seal_allowlist(self):
        verifier = offline_capture_verifier(DEV10_TERMINAL_SEAL, DEV10_COMMIT, fixture=False)
        self.assertEqual(verifier, DEV10_TERMINAL_VERIFIER)
        self.assertIsNone(offline_capture_verifier(DEV10_TERMINAL_SEAL, DEV10_COMMIT, fixture=True))
        self.assertIsNone(offline_capture_verifier(DEV10_TERMINAL_SEAL, STOP_COMMIT, fixture=False))
        self.assertIsNone(offline_capture_verifier(D011_OFFLINE_SEAL, DEV10_COMMIT, fixture=False))
        with self.assertRaisesRegex(ValueError, "unapproved SIM Producer commit"):
            allowlisted_producer(verifier["commit"])

        cases = ((D011_OFFLINE_SEAL, False, verifier), (DEV10_TERMINAL_SEAL, True, verifier),
                 (DEV10_TERMINAL_SEAL, False, {**verifier, "patch_sha256": "0" * 64}))
        with TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="dev10-terminal-") as tmp:
            scratch = Path(tmp)
            with patch("phase6_frozen_sim.install_dev10_terminal_verifier") as install:
                for seal, fixture, override in cases:
                    with self.subTest(seal=seal, fixture=fixture), self.assertRaisesRegex(ValueError, "approved seal scope"):
                        verify_capture(scratch, seal, scratch, fixture=fixture, producer=DEV10_COMMIT, offline_verifier=override)
                install.assert_not_called()
