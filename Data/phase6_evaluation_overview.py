"""Read-only overview of sealed, actual Phase 6 Batch plans and physical Attempts."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import math
import re

from phase6_ingest import directory, integer, json_object, read_file, require
from phase6_live import CARLA, verified_artifact
from phase6_native_infra import stored_ids
from phase6_sim_export_check import STREAM_PATHS, rows

ATTEMPT_SEQUENCE = re.compile(r"([0-9]{6})-[0-9a-f]{32}")
TERMINAL = {"completed", "driving_failed"}
ERROR = {"infrastructure_error", "sensor_error", "model_execution_error", "interrupted"}
GAPS = {"partial", "missing_error", "missing", "invalid", "unavailable"}
DEV10_REGISTRY = "1c9e64ff33fbb76f4aa0fd958f0eee3a07ae6fa350750e20b2e40ac4dba59632"
# The ordered set in CARLA/phase6_routes.json, frozen and checked in the SIM handoff.
DEV10_ROUTES = {
    3514: ("Town13", "ParkingExit", "f12952f3e85f3bab60bb28e8dd7de13706b127412150ece121f920b997ac677f"),
    3255: ("Town13", "ParkingCrossingPedestrian", "b4d131a596371e29243fdf484f1b30bbaec9cbb892e20636138847608210d3f0"),
    26405: ("Town15", "StaticCutIn", "90b85d88982987bf88730821d12830427754487b92a09305d6912e5cceab321a"),
    25381: ("Town05", "HazardAtSideLane", "f8acfa4ded0cfe58085866d5eec4de70f27cd2c30a53615b23753b725e92ec61"),
    25378: ("Town03", "YieldToEmergencyVehicle", "f364022bd93f561901f82c02596fb6f2ef922352f86c9eb5b4c1b085e4faff55"),
    25424: ("Town11", "ConstructionObstacleTwoWays", "4bfff4a16b9ddf8e3b3eccec1323112665aa96856041d2c80327968805b1b313"),
    2091: ("Town12", "NonSignalizedJunctionLeftTurn", "b2caab599f7f1bae39ae784ae058fa4fdecf00d0de9f7f4bfa283a6ef0c1b6e1"),
    27494: ("Town04", "BlockedIntersection", "02bf813559f36414feeffe4a08271ee5c48fcf296c8ac44779e0348c84698605"),
    17569: ("Town12", "SequentialLaneChange", "d5a4d395b6371724c9737a0c14b2d167a61805472f4daa7320a2d1b79340720b"),
    28198: ("Town15", "SignalizedJunctionLeftTurnEnterFlow", "3782ec2b29fe2f315560cd4964ca5885eb3e4ee70712b0b6b1208ce11da4a60d"),
}
EXPOSURES = STREAM_PATHS["exposures"]
OFFICIAL = "official/checkpoint_endpoint.json"
SCENARIO_PREVIEW_LIMIT = 20
# LEAD 3764f796's Bench2Drive RouteRecord initializes all twelve lists.
OFFICIAL_ROUTE_INFRACTION_KEYS = frozenset({
    "collisions_layout", "collisions_pedestrian", "collisions_vehicle", "red_light", "stop_infraction",
    "outside_route_lanes", "min_speed_infractions", "yield_emergency_vehicle_infractions",
    "scenario_timeouts", "route_dev", "vehicle_blocked", "route_timeout",
})


def sealed_json(seal, receipt, folder, name):
    spec = seal.meta["files"][name]
    path = verified_artifact(folder, receipt, name)
    with directory(path.parent) as fd:
        raw = read_file(fd, path.name, spec["bytes"])
    require(sha256(raw).hexdigest() == spec["sha256"], "overview source differs from sealed payload")
    return json_object(raw)


def official_infraction_inventory_error(record):
    if "infractions" not in record:
        return "official_infraction_inventory_missing"
    inventory = record["infractions"]
    if not isinstance(inventory, dict) or any(
            not isinstance(messages, list) or any(not isinstance(message, str) for message in messages)
            for messages in inventory.values()):
        return "official_infraction_inventory_malformed"
    if not OFFICIAL_ROUTE_INFRACTION_KEYS <= inventory.keys():
        return "official_infraction_inventory_incomplete"
    if "num_infractions" not in record:
        return "official_infraction_count_missing"
    count = record["num_infractions"]
    if not integer(count):
        return "official_infraction_count_malformed"
    if count != sum(len(messages) for messages in inventory.values()):
        return "official_infraction_count_mismatch"
    return None


@dataclass(frozen=True)
class Attempt:
    seal: object
    receipt: dict
    folder: object
    run: dict
    attempt: dict
    outcome: dict

    @property
    def identity(self):
        return self.seal.scope["evaluation_run_id"], self.seal.scope["attempt_id"]

    @property
    def group(self):
        return self.seal.scope["evaluation_batch_id"], self.seal.meta["files"]["run.json"]["sha256"]

    @property
    def sequence(self):
        match = ATTEMPT_SEQUENCE.fullmatch(self.identity[1])
        return int(match[1]) if match else None

    @property
    def route(self):
        return self.seal.scope["route_id"]

    @property
    def state(self):
        return self.outcome["state"]

    @property
    def has_evidence_gap(self):
        return any(self.seal.meta[name].get("state") in GAPS for name in ("telemetry", "evidence"))

    def official(self):
        metadata = self.seal.meta
        if (self.state not in TERMINAL or metadata["official"].get("state") != "present"
                or metadata["statistics"].get("official_route_result_eligible") is not True or OFFICIAL not in metadata["files"]):
            return None
        original = self.outcome.get("official_record")
        if not isinstance(original, dict) or original.get("route_id") != f"RouteScenario_{self.route}_rep0":
            return None
        verified_artifact(self.folder, self.receipt, OFFICIAL)
        return original

    def exposures(self):
        telemetry = self.seal.meta["telemetry"]
        state = telemetry.get("streams", {}).get("exposures")
        summary = {"state": state, "confirmed_exposed": None, "confirmed_unexposed": None, "observed_scenarios": None,
                   "scenarios": [], "remaining_scenarios": 0}
        if EXPOSURES not in self.seal.meta["files"]:
            if state == "no_records":
                return {**summary, "observed_scenarios": 0, "reason": "no_exposure_records"}
            return {**summary, "reason": telemetry.get("reason") or "exposure_source_unavailable"}

        path = verified_artifact(self.folder, self.receipt, EXPOSURES)
        observed = {}
        for row in rows(path):
            require(all(row.get(key) == value for key, value in self.seal.scope.items()), "scenario exposure scope differs from Attempt")
            scenario = observed.setdefault(row["scenario_id"], {
                "scenario_id": row["scenario_id"], "scenario_type": row.get("scenario_type"),
                "activation_seen": None, "exposed": None, "outcome": None,
            })
            if row.get("actual_active") is True or (row.get("evidence") or {}).get("activation_seen") is True:
                scenario["activation_seen"] = True
            if row.get("exposed") is True:
                scenario["exposed"] = True
                if row.get("valid") is True and row.get("outcome") in {"success", "failure"}:
                    scenario["outcome"] = row["outcome"]
            elif row.get("exposed") is False and row.get("outcome") == "unexposed" and scenario["exposed"] is None:
                scenario["exposed"] = False
        if not observed:
            return {**summary, "observed_scenarios": 0, "reason": "no_exposure_records"}
        sample = sorted(observed.values(), key=lambda item: item["scenario_id"])
        return {**summary, "reason": None, "observed_scenarios": len(sample),
                "confirmed_exposed": sum(row["exposed"] is True for row in sample),
                "confirmed_unexposed": sum(row["exposed"] is False for row in sample),
                "scenarios": sample[:SCENARIO_PREVIEW_LIMIT], "remaining_scenarios": max(0, len(sample) - SCENARIO_PREVIEW_LIMIT)}


def read_attempt(store, run, attempt):
    seal, receipt, folder = store.read(run, attempt)
    require(seal.meta["source_kind"] == CARLA, "overview only accepts actual CARLA Attempts")
    original = sealed_json(seal, receipt, folder, "run.json")
    attempt_doc = sealed_json(seal, receipt, folder, "attempt.json")
    outcome = sealed_json(seal, receipt, folder, "outcome.json")
    scope = seal.scope
    require(original.get("data_role") == "evaluation_only" and original.get("run_id") == scope["evaluation_batch_id"]
            and attempt_doc.get("run_id") == scope["evaluation_batch_id"] and attempt_doc.get("route") == scope["route_id"]
            and all(attempt_doc.get(key) == scope[key] for key in ("evaluation_batch_id", "evaluation_run_id", "attempt_id"))
            and receipt.get("execution_state") == outcome.get("state"), "overview source does not match Attempt identity")
    return Attempt(seal, receipt, folder, original, attempt_doc, outcome)


def collect(capture, infra, *, batch=None):
    grouped = defaultdict(list)
    identities = defaultdict(set)
    exact = set()
    actual_capture = capture if capture is not None and capture.kind == CARLA else None
    for store in (actual_capture, infra):
        if store is None or (batch is not None and getattr(store, "batch_id", batch) != batch):
            continue
        for run, attempt in stored_ids(store.root / "sealed"):
            item = read_attempt(store, run, attempt)
            identities[item.identity].add(item.seal.digest)
            if (batch is not None and item.group[0] != batch) or (item.identity, item.seal.digest) in exact:
                continue
            exact.add((item.identity, item.seal.digest))
            grouped[item.group].append(item)
    conflicts = {key for key, digests in identities.items() if len(digests) > 1}
    return grouped, conflicts


def plan_rows(run):
    ids, routes = run.get("route_ids"), run.get("routes")
    if not isinstance(ids, list) or not ids or not all(integer(route) for route in ids) or len(set(ids)) != len(ids):
        return None
    if not isinstance(routes, list) or not all(isinstance(item, dict) for item in routes) or ids != [row.get("route") for row in routes]:
        return None
    return [{"route_id": item["route"], "town": item.get("town"), "scenario": item.get("scenario"), "xml_sha256": item.get("xml_sha256")}
            for item in routes]


def score(record, key):
    value = (record.get("scores") or {}).get(key) if record else None
    return value if type(value) in (float, int) and 0 <= value <= 100 and math.isfinite(value) else None


def aggregate(records, key, planned):
    values = [value for row in records if (value := score(row, key)) is not None]
    return {"value": math.fsum(values) / len(values) if values else None, "denominator": len(values), "planned": planned,
            "reason": None if values else "no_valid_official_values"}


def dev10_progress(run, plans, records):
    if run.get("set") != "dev10":
        return {"benchmark_routes": None, "registry_state": "different_evaluation_set", "success_rate": None,
                "reason": "not_dev10"}
    trusted = run.get("manifest_sha256") == DEV10_REGISTRY
    ids = [entry["route_id"] for entry in plans] if plans else []
    matching_routes = all(DEV10_ROUTES.get(entry["route_id"]) == (entry["town"], entry["scenario"], entry["xml_sha256"])
                          for entry in plans or [])
    if not trusted or not ids or not matching_routes:
        state, reason = "unconfirmed", "dev10_registry_unconfirmed"
    elif set(ids) != set(DEV10_ROUTES):
        state, reason = "subset", "dev10_plan_is_subset"
    elif len(records) != len(DEV10_ROUTES):
        state, reason = "full", "dev10_first_results_incomplete"
    else:
        # The frozen Producer has no authoritative DriveTransformer SR or research-eligible initial cohort.
        state, reason = "full", "dev10_success_basis_unverified"
    return {"benchmark_routes": len(DEV10_ROUTES), "registry_state": state, "success_rate": None, "reason": reason}


class Batch:
    def __init__(self, items, conflicts):
        self.items, self.conflicts = items, conflicts
        self.run = items[0].run
        self.plan = plan_rows(self.run)
        self.by_route = defaultdict(list)
        for item in sorted(items, key=lambda row: (row.sequence is None, row.sequence, row.identity, row.seal.digest)):
            self.by_route[item.route].append(item)

    def primary(self, route):
        first = [item for item in self.by_route.get(route, ()) if item.sequence == 1]
        if len(first) == 1 and first[0].identity not in self.conflicts:
            return first[0]
        return None

    def summary(self, variant_count):
        run = self.run
        batch, plan_sha = self.items[0].group
        planned = len(self.plan) if self.plan is not None else None
        planned_ids = {route["route_id"] for route in self.plan or []}
        attempted = {route for route in planned_ids if route in self.by_route}
        first = [item for route in attempted if (item := self.primary(route)) is not None]
        records = [record for item in first if (record := item.official()) is not None]
        counts = {"received_attempts": len(self.items), "received_routes": len(self.by_route),
                  "later_attempts": sum(item.sequence is not None and item.sequence > 1 for item in self.items),
                  "seal_conflict_attempts": sum(item.identity in self.conflicts for item in self.items),
                  "outside_plan_attempts": sum(item.route not in planned_ids for item in self.items) if self.plan is not None else None,
                  "planned": planned, "attempted": len(attempted), "valid": len(records), "errors": sum(item.state in ERROR for item in first),
                  "missing_first": len(attempted) - len(first), "unreceived": planned - len(attempted) if planned is not None else None,
                  "evidence_incomplete": sum(item.has_evidence_gap for item in first)}
        counts["first_unconfirmed"] = len(first) - counts["valid"] - counts["errors"]
        if planned is None:
            for key in ("attempted", "valid", "errors", "missing_first", "first_unconfirmed", "evidence_incomplete"):
                counts[key] = None
        protocol = run.get("protocol") or {}
        trigger = run.get("phase6_evidence") or {}
        return {"evaluation_batch_id": batch, "plan_sha256": plan_sha, "plan_variant_count": variant_count,
                "plan_reason": None if self.plan is not None else "plan_missing_or_inconsistent",
                "evaluation_set": run.get("set"), "source_kind": CARLA, "model": run.get("model") or {},
                "started_at": run.get("started_at"), "traffic_seed": protocol.get("traffic_manager_seed"),
                "protocol_schema": run.get("schema"), "protocol_manifest_sha256": run.get("manifest_sha256"),
                "evaluation_policy_version": protocol.get("policy_version"), "trigger_policy_version": trigger.get("policy_version"),
                "trigger_source_sha256": (trigger.get("sources") or {}).get("phase6_evidence.py"),
                "counts": counts, "profile": self.items[0].seal.meta.get("profile"),
                "official": {"driving_score": aggregate(records, "score_composed", planned),
                             "route_completion": aggregate(records, "score_route", planned), **dev10_progress(run, self.plan, records)}}

    def entries(self):
        remaining = set(self.by_route)
        for route in self.plan or []:
            route_id = route["route_id"]
            remaining.discard(route_id)
            if route_id not in self.by_route:
                yield route, None, "unreceived"
                continue
            primary = self.primary(route_id)
            if primary is None:
                yield route, None, "first_unconfirmed"
            else:
                yield route, primary, "first"
            for item in self.by_route[route_id]:
                if item is not primary:
                    yield route, item, "later" if item.sequence is not None and item.sequence > 1 else "first_unconfirmed"
        for route in sorted(remaining):
            for item in self.by_route[route]:
                yield {"route_id": route}, item, "outside_plan" if self.plan is not None else "plan_unconfirmed"

    def entries_page(self, offset, limit, detail_url):
        result, total = [], 0
        for total, (route, item, role) in enumerate(self.entries(), 1):
            if not offset < total <= offset + limit:
                continue
            row = {"plan": route, "attempt_kind": role, "attempt": None}
            if item is not None:
                conflict = item.identity in self.conflicts
                official = None if conflict else item.official()
                telemetry = item.seal.meta["telemetry"]
                row["attempt"] = {
                    **item.seal.scope, "manifest_sha256": item.seal.digest, "sequence": item.sequence, "state": item.state,
                    "started_at": item.attempt.get("started_at"), "recorded_at": item.outcome.get("recorded_at"),
                    "reason": item.outcome.get("reason"), "reported_failure": item.receipt.get("reported_failure"),
                    "official_status": official.get("status") if official else None, "official_reason": (
                        None if official else "attempt_seal_conflict" if conflict else item.seal.meta["official"].get("reason")
                        or "official_result_unconfirmed"),
                    "driving_score": score(official, "score_composed"), "route_completion": score(official, "score_route"),
                    "telemetry_state": telemetry.get("state"), "evidence_state": item.seal.meta["evidence"].get("state"),
                    "official_event_rows": (telemetry.get("records") or {}).get("official_events")
                    if (telemetry.get("streams") or {}).get("official_events") in {"present", "no_records"} else None,
                    "exposure": None if conflict else item.exposures(), "url": None if conflict else detail_url(item),
                }
            result.append(row)
        return {"entries": result, "total": total, "offset": offset, "limit": limit}


def plan_variants(groups):
    return Counter(batch for batch, _ in groups)
