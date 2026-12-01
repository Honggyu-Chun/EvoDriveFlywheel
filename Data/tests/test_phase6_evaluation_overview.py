"""Exercise the overview against real sealed error receipts and in-memory counting cases."""

from dataclasses import dataclass
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_evaluation_overview import (
    Attempt, Batch, DEV10_REGISTRY, DEV10_ROUTES, collect, plan_rows, plan_variants,
)
from phase6_ingest import TRANSFER_ROOT
from phase6_native_capture import NativeCaptureStore
from test_phase6_evaluation_catalog import SCOPES


@dataclass
class CountCase:
    run: dict
    route: int
    sequence: int
    state: str = "completed"
    value: float | None = None
    tag: str = ""
    plan_digest: str = "test-plan"
    has_evidence_gap: bool = False

    @property
    def identity(self):
        return f"case-{self.route}", f"case-{self.sequence}-{self.tag}"

    @property
    def group(self):
        return "test-batch", self.plan_digest

    @property
    def seal(self):
        return SimpleNamespace(digest=f"digest-{self.tag}", meta={})

    def official(self):
        return None if self.value is None else {"scores": {"score_route": self.value, "score_composed": self.value}}


def plan(picked=DEV10_ROUTES):
    return {"set": "dev10", "manifest_sha256": DEV10_REGISTRY, "route_ids": list(picked),
            "routes": [{"route": route, "town": DEV10_ROUTES[route][0], "scenario": DEV10_ROUTES[route][1],
                        "xml_sha256": DEV10_ROUTES[route][2]} for route in picked]}


class OverviewCountTests(unittest.TestCase):
    def test_partial_plan_and_later_attempt_have_separate_denominators(self):
        run = plan([3514, 3255, 26405])
        first = CountCase(run, 3514, 1, "infrastructure_error", has_evidence_gap=True)
        second = CountCase(run, 3514, 2, value=90)
        repeat_only = CountCase(run, 3255, 2, value=100)
        outside = CountCase(run, 25381, 1, value=70)
        batch = Batch([outside, repeat_only, second, first], set())
        stats = batch.summary(1)
        self.assertEqual(stats["counts"], {"planned": 3, "attempted": 2, "valid": 0, "errors": 1, "unreceived": 1,
                                           "missing_first": 1, "first_unconfirmed": 0, "evidence_incomplete": 1,
                                           "received_attempts": 4, "received_routes": 3, "later_attempts": 2,
                                           "outside_plan_attempts": 1, "seal_conflict_attempts": 0})
        self.assertEqual(stats["official"]["driving_score"]["denominator"], 0)
        self.assertIsNone(stats["official"]["success_rate"])
        self.assertEqual(stats["official"]["reason"], "dev10_plan_is_subset")
        entries = [(row["route_id"], role) for row, _, role in batch.entries()]
        self.assertEqual(entries, [(3514, "first"), (3514, "later"), (3255, "first_unconfirmed"), (3255, "later"),
                                   (26405, "unreceived"), (25381, "outside_plan")])

    def test_full_dev10_roster_and_valid_score_do_not_imply_success_evidence(self):
        run = plan()
        first = [CountCase(run, route, 1, value=50 if index else 0) for index, route in enumerate(DEV10_ROUTES)]
        partial = Batch(first[:-1], set()).summary(1)
        self.assertEqual(partial["official"]["reason"], "dev10_first_results_incomplete")
        self.assertEqual(partial["official"]["driving_score"]["denominator"], 9)
        full = Batch(first, set()).summary(1)
        self.assertEqual(full["counts"]["valid"], 10)
        self.assertEqual(full["official"]["driving_score"]["value"], 45)
        self.assertEqual(full["official"]["route_completion"]["denominator"], 10)
        self.assertEqual(full["official"]["reason"], "dev10_success_basis_unverified")
        self.assertIsNone(full["official"]["success_rate"])
        run["routes"][0]["xml_sha256"] = "0" * 64
        self.assertEqual(Batch(first, set()).summary(1)["official"]["reason"], "dev10_registry_unconfirmed")

    def test_missing_plan_conflicts_and_duplicate_first_sequence_are_not_counted(self):
        run = plan([3514])
        one = CountCase(run, 3514, 1, value=30, tag="one")
        two = CountCase(run, 3514, 1, value=100, tag="two")
        self.assertEqual(Batch([one, two], set()).summary(1)["counts"]["missing_first"], 1)
        conflict = Batch([one], {one.identity}).summary(1)
        self.assertEqual(conflict["counts"]["seal_conflict_attempts"], 1)
        self.assertEqual(conflict["counts"]["valid"], 0)
        run["route_ids"].append(3514)
        self.assertIsNone(plan_rows(run))
        unknown = Batch([one], set()).summary(1)
        self.assertIsNone(unknown["counts"]["planned"])
        self.assertIsNone(unknown["counts"]["valid"])
        self.assertEqual(unknown["counts"]["received_attempts"], 1)

    def test_collection_groups_by_exact_plan_and_detects_conflicting_seals(self):
        run = plan([3514])
        first = CountCase(run, 3514, 1)
        split = CountCase(run, 3255, 1, plan_digest="different-plan")
        @dataclass
        class DifferentSeal(CountCase):
            @property
            def seal(self):
                return SimpleNamespace(digest="changed-seal", meta={})

        changed = DifferentSeal(run, 3514, 1, plan_digest=split.plan_digest)
        capture = SimpleNamespace(root=Path("test-capture"), kind="carla_evaluation")
        infra = SimpleNamespace(root=Path("test-infra"))
        with patch("phase6_evaluation_overview.stored_ids", side_effect=[[("r", "a")], [("r", "a")] * 3]), \
                patch("phase6_evaluation_overview.read_attempt", side_effect=[first, first, split, changed]):
            groups, conflicts = collect(capture, infra)
        self.assertEqual(plan_variants(groups), {"test-batch": 2})
        self.assertEqual(groups[first.group], [first])
        self.assertEqual(groups[split.group], [split, changed])
        self.assertEqual(conflicts, {first.identity})


@unittest.skipUnless(all(os.environ.get(key) for key in SCOPES), "requires existing isolated Dashboard sources")
class OverviewSealedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        syn, cls.capture, infra = (Path(os.environ[key]) for key in SCOPES)
        env = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="overview-test-")
        cls.addClassCleanup(env.cleanup)
        cls.app = create_app(Path(env.name), "fixture", {
            "username": "overview-fixture", "password_hash": generate_password_hash("fixture"), "secret_key": "fixture-only",
        }, "verification", evaluation_root=syn, pilot_native_capture_root=cls.capture, pilot_native_infra_root=infra)

    def setUp(self):
        self.client = self.app.test_client()
        self.origin = "https://overview-test.invalid"

    def get(self, path):
        return self.client.get(path, base_url=self.origin)

    def login(self):
        self.assertEqual(self.client.post("/api/login", base_url=self.origin, json={
            "username": "overview-fixture", "password": "fixture",
        }).status_code, 200)

    def test_actual_set_a_scores_null_and_cpu_synthetic_excluded(self):
        base = "/api/evaluation-catalog/overview"
        self.assertEqual(self.get(base).status_code, 401)
        self.login()
        page = self.get(base).get_json()
        self.assertEqual(page["total"], 1)
        batch = page["batches"][0]
        self.assertEqual(batch["evaluation_batch_id"], "aa18f4a3572a484bbd5fa5b64c0a0de7")
        self.assertEqual((batch["evaluation_set"], batch["source_kind"], batch["traffic_seed"]), ("set_a", "carla_evaluation", 0))
        self.assertEqual(batch["model"]["checkpoint_sha256"], "807839b53d82347da7911a94a44b7d9dd23afbbb0080ca6c04360d91713c71d3")
        self.assertEqual(batch["protocol_manifest_sha256"], DEV10_REGISTRY)
        self.assertIn("2026-12-01T09:04:03", batch["started_at"])
        self.assertIsNone(batch["trigger_policy_version"])
        self.assertEqual([batch["counts"][key] for key in ("planned", "attempted", "valid", "errors", "unreceived", "evidence_incomplete")],
                         [2, 2, 0, 2, 0, 2])
        for key in ("driving_score", "route_completion"):
            self.assertEqual(batch["official"][key], {"value": None, "denominator": 0, "planned": 2, "reason": "no_valid_official_values"})
        self.assertIsNone(batch["official"]["success_rate"])
        routes = batch["routes_url"]
        self.assertEqual(self.app.test_client().get(routes, base_url=self.origin).status_code, 401)
        rows = self.get(routes).get_json()["entries"]
        self.assertEqual([row["plan"]["route_id"] for row in rows], [27529, 25975])
        self.assertEqual([row["plan"]["scenario"] for row in rows], ["PedestrianCrossing", "VanillaSignalizedTurnEncounterGreenLight"])
        for row in rows:
            item = row["attempt"]
            self.assertEqual((row["attempt_kind"], item["state"]), ("first", "infrastructure_error"))
            self.assertIsNone(item["exposure"]["confirmed_exposed"])
            self.assertIsNone(item["official_event_rows"])
            self.assertIsNone(item["official_status"])
            scope = parse_qs(urlsplit(item["url"]).query)
            native = "/api/pilot/" + "/".join(scope[key][0] for key in ("run", "attempt", "sha"))
            self.assertEqual(self.get(native).get_json()["evaluation_batch_id"], batch["evaluation_batch_id"])
        fixture_page = self.get("/api/evaluation-catalog?source=verification").get_json()
        self.assertCountEqual([item["source_kind"] for item in fixture_page["attempts"]],
                              ["cpu_contract_fixture", "synthetic_producer_fixture"])
        self.assertEqual(self.get("/api/evaluation-catalog").get_json()["total"], 4)

    def test_scope_and_page_fail_closed(self):
        self.login()
        base = "/api/evaluation-catalog/overview"
        batch = self.get(base).get_json()["batches"][0]
        path = batch["routes_url"]
        for url in [path.rsplit("/", 1)[0] + "/" + "0" * 64, base + "/unknown-batch/" + batch["plan_sha256"]]:
            self.assertEqual(self.get(url).status_code, 404)
        self.assertIn(self.get(base + "/%2e%2e/" + batch["plan_sha256"]).status_code, (400, 404))
        for query in ["limit=0", "limit=101", "offset=-1", "offset=abc"]:
            self.assertEqual(self.get(base + "?" + query).status_code, 400)
            self.assertEqual(self.get(path + "?" + query).status_code, 400)
        data = self.get(path + "?offset=1&limit=1").get_json()
        self.assertEqual(data["total"], 2)
        self.assertEqual([row["plan"]["route_id"] for row in data["entries"]], [25975])
        self.assertGreaterEqual(self.client.post(path, base_url=self.origin, json={}).status_code, 400)

    def test_cpu_original_exposure_is_observation_not_research_eligibility(self):
        store = NativeCaptureStore(self.capture)
        item = store.listing(0, 100)["attempts"][0]
        seal, receipt, folder = store.read(item["evaluation_run_id"], item["attempt_id"])
        attempt = Attempt(seal, receipt, folder, {}, {}, receipt["outcome"])
        self.assertIsNone(attempt.official())
        exposure = attempt.exposures()
        self.assertEqual(exposure["observed_scenarios"], 1)
        self.assertEqual(exposure["confirmed_exposed"], 0)
        self.assertIsNone(exposure["scenarios"][0]["exposed"])
        self.assertTrue(exposure["scenarios"][0]["activation_seen"])
