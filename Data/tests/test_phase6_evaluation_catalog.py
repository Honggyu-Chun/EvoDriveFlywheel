"""Dashboard catalog keeps three evaluation sources on their sealed read paths."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlsplit

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_ingest import TRANSFER_ROOT

SCOPES = ("EVO_UI_SYNTHETIC", "EVO_UI_CAPTURE", "EVO_UI_INFRA")


@unittest.skipUnless(all(os.environ.get(key) for key in SCOPES), "requires the isolated Dashboard fixtures")
class EvaluationCatalogTests(unittest.TestCase):
    def test_catalog_combines_sources_and_respects_seal_and_login(self):
        eval_root, capture, infra = (Path(os.environ[key]) for key in SCOPES)
        with TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="review-page-") as tmp:
            expert = Path(tmp)
            creds = {"username": "preview", "password_hash": generate_password_hash("fixture"), "secret_key": "fixture"}
            app = create_app(expert, "preview", creds, "verification", evaluation_root=eval_root,
                             pilot_native_capture_root=capture, pilot_native_infra_root=infra)
            client, anonymous = app.test_client(), app.test_client()
            origin = "https://native-page-test.invalid"

            def get(url):
                return client.get(url, base_url=origin)

            with get("/evaluation-review") as response:
                self.assertEqual(response.status_code, 200)
            self.assertEqual(get("/api/evaluation-catalog").status_code, 401)
            self.assertEqual(client.post("/api/login", base_url=origin, json={"username": "preview", "password": "fixture"}).status_code, 200)
            self.assertTrue(get("/api/collections").get_json()["evaluation_catalog"])
            catalog = get("/api/evaluation-catalog").get_json()
            self.assertEqual(catalog["total"], 4)
            self.assertEqual(len(get("/api/evaluation-catalog?offset=1&limit=1").get_json()["attempts"]), 1)
            self.assertEqual(get("/api/evaluation-catalog?limit=101").status_code, 400)
            for item in catalog["attempts"]:
                page = item["url"]
                with get(page) as response:
                    self.assertEqual(response.status_code, 200)
                params = parse_qs(urlsplit(page).query)
                identity = "/".join(params[key][0] for key in ("run", "attempt", "sha"))
                source = params["source"][0]
                detail = f"/api/{'pilot' if source == 'native' else 'evaluation'}/{identity}"
                self.assertEqual(anonymous.get(detail, base_url=origin).status_code, 401)
                result = get(detail)
                self.assertEqual(result.status_code, 200)
                doc = result.get_json()
                self.assertEqual(doc["manifest_sha256"], params["sha"][0])
                self.assertFalse(doc["expert_eligible"])
                if item["execution_state"] == "infrastructure_error":
                    self.assertEqual(get(detail + "/videos").status_code, 404)
                    with get(detail + "/artifacts/outcome.json") as response:
                        self.assertEqual(response.status_code, 200)
                if item["source_kind"] == "cpu_contract_fixture":
                    self.assertEqual(get(detail + "?limit=1").get_json()["core_artifacts"]["run.json"]["role"], "run_manifest")
                    rows = get(detail + "/timeline/route_overview?compact=1").get_json()["frames"]
                    self.assertEqual(rows[1]["capture"]["missing_tiles"], ["rgb_6"])
                    self.assertNotIn("cameras", rows[1]["capture"])
                    stale = detail.rsplit("/", 1)[0] + "/" + "0" * 64
                    self.assertEqual(get(stale).status_code, 409)
                    self.assertEqual(client.post(detail + "/review", base_url=origin, json={}).status_code, 404)
                if source == "synthetic":
                    with get(page.replace("source=synthetic&", "")) as response:
                        self.assertEqual(response.status_code, 200)
                    event = doc["official_events"][0]["event_id"]
                    self.assertFalse(get(f"{detail}/review?event_id={event}").get_json()["write_enabled"])
