"""Verify and export the retained LEAD pool provenance, without publishing datasets."""

import argparse
from collections import Counter, defaultdict
import csv
from hashlib import sha256
from io import StringIO
import json
import os
import re
import stat

from phase6_feature_exchange import CHECKSUM_LINE, REVISION, VIEWS, anchor_key, compare_exchange, load_train, version_data_anchors
from phase6_ingest import INCOMING, PROJECT_ROOT, TRANSFER_ROOT, digest_text, directory, integer, json_object, read_file, require


RECEIPT = TRANSFER_ROOT / "reference/train-pool-provenance-v01"
WAVE5 = TRANSFER_ROOT / "wave5"
REVISION_REPOSITORY = "ln2697/lead-123d"
POOL_SCHEMA = "phase6-lead-pool-provenance/v0.1"
POOL_SHA = "267368774355314e6c85f35be935c98f4dadbfc488732237ee7499ddb763d914"
W3_INDEX_SHA = "2d105539a54a3d4e880706d6b77575d9e3057b7a92e20927c40ec676e07641ae"
PAYLOADS = {"exchange-spec.md", "pool-provenance.json", "scenario-pool.csv", "source-lock.json",
            "w3-field-coverage.csv", "w3-field-coverage.json"}
PATH_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
TIME_KINDS = ("actual", "estimated", "unknown", "not_applicable_static")


def read_receipt(path=RECEIPT, expected=POOL_SHA):
    with directory(path) as fd:
        require(set(os.listdir(fd)) == PAYLOADS | {"manifest.json", "SHA256SUMS"}, "pool file inventory mismatch")
        raw = read_file(fd, "manifest.json")
        require(sha256(raw).hexdigest() == digest_text(expected), "pool manifest digest mismatch")
        manifest = json_object(raw)
        require(manifest["bundle_id"] == "train-pool-provenance-v01" and manifest["schema_version"] == POOL_SCHEMA
                and manifest["dataset_revision"] == REVISION and manifest["eligibility_state"] == "unknown"
                and manifest["independent_sampling_unit"] == "logical_log_path_group",
                "unexpected pool revision, scope or eligibility")
        require(manifest["files"].keys() == PAYLOADS, "pool manifest inventory mismatch")
        raw_index = read_file(fd, "SHA256SUMS")
        index = {}
        for line in raw_index.decode("utf-8").splitlines():
            match = CHECKSUM_LINE.fullmatch(line)
            require(match is not None, "invalid pool checksum entry")
            value, name = match.groups()
            require(name not in index, "duplicate pool checksum entry")
            index[name] = value
        require(index == {"manifest.json": expected, **{k: v["sha256"] for k, v in manifest["files"].items()}},
                "pool index differs from the pinned manifest")
        files = {}
        for name, entry in manifest["files"].items():
            require(integer(entry["bytes"]), "invalid pool file size")
            payload = read_file(fd, name, entry["bytes"])
            require(sha256(payload).hexdigest() == index[name], f"pool file hash mismatch: {name}")
            files[name] = payload
        return manifest, files, {
            "manifest_sha256": expected, "index_sha256": sha256(raw_index).hexdigest(), "files": len(files) + 2,
            "bytes": len(raw) + len(raw_index) + sum(map(len, files.values())),
        }


def safe_relative(value):
    require(isinstance(value, str) and all(PATH_PART.fullmatch(part) for part in value.split("/")),
            "unsafe provenance path")
    return value


def optional_unknown(mapping, keys, scope):
    require(all(key in mapping and mapping[key] is None for key in keys), f"unsupported {scope} claim")


def partition_counts(group):
    both, normal, perturbed = (group[key] for key in ("both_views", "normal_only", "perturbed_only"))
    require(all(integer(n) for n in (both, normal, perturbed)), "invalid view partition")
    require(group["logical_logs"] == both + normal + perturbed
            and group["view_specific_logs"] == both * 2 + normal + perturbed
            and group["per_view"].keys() == VIEWS
            and group["per_view"]["normal_view"]["view_logs"] == both + normal
            and group["per_view"]["perturbated_view"]["view_logs"] == both + perturbed,
            "view and logical log denominators disagree")
    return {key: group[key] for key in ("logical_logs", "view_specific_logs", "both_views", "normal_only", "perturbed_only")}


def csv_rows(payload):
    return list(csv.DictReader(StringIO(payload.decode("utf-8"))))


def csv_text(value):
    return "" if value is None else str(value)


def scoped_log_key(scenario, log, view=None):
    require(all(isinstance(k, str) and PATH_PART.fullmatch(k) for k in (scenario, log)), "invalid log identity")
    return (scenario, log, view) if view is not None else (scenario, log)


def validate_partitions(pool, scenario_csv):
    require(pool["schema_version"] == POOL_SCHEMA and pool["dataset_repository"] == REVISION_REPOSITORY
            and pool["dataset_revision"] == REVISION, "wrong official pool identity")
    available, inspected = pool["available_pool"], pool["inspected_pool"]
    optional_unknown(available, ("actual_scenario_exposures", "encounters", "official_release_split",
                                 "release_camera_anchors", "release_scene_ids_or_episodes"), "available outcomes")
    optional_unknown(inspected, ("encounters", "verified_exposures", "release_split", "map_geometry_joins_confirmed"), "inspected outcomes")
    eligible = pool["release_eligibility"]["eligible_training_pool"]
    optional_unknown(eligible, ("logical_logs", "scenes", "phase6_approval"), "eligible pool")
    require(eligible["state"] == "unknown" and eligible["reason"], "unsupported eligibility state")
    rows, label_rows = pool["scenarios"], {row["scenario_path_label"]: row for row in scenario_csv}
    require(len(rows) == len(scenario_csv) == len(label_rows) == available["scenarios"] == 43, "43 scenario groups expected")
    observed = defaultdict(set)
    scoped = {}
    streams = Counter()
    for row in inspected["scope_rows"]:
        scenario, log, view = scoped_log_key(row["scenario"], row["log"], row["view"])
        require(view in VIEWS and row["source_path"] == f"logs/{view}/{scenario}/{log}"
                and (scenario, log, view) not in scoped, "invalid inspected log view or duplicate")
        scoped[scenario, log, view] = row
        observed[scenario, view].add(log)
        streams[view] += len(set(row["streams_read"]))
    summaries = {"available": Counter(), "inspected": Counter()}
    available_files = Counter()
    available_bytes = Counter()
    seen = set()
    for scenario in rows:
        label = scenario["scenario_path_label"]
        require(label in label_rows and label not in seen, "missing or duplicate scenario path label")
        optional_unknown(scenario, ("verified_exposure_count", "official_train_validation_split"), "scenario exposure or split")
        seen.add(label)
        source_csv = label_rows[label]
        expected = {"dataset_revision": REVISION, "scenario_path_label": label,
                    "w3_sampled_camera_anchors": scenario["sampled_w3_camera_anchors"],
                    "actual_exposure_count": None, "official_release_training_split": None}
        for name, totals in summaries.items():
            group = scenario[name]
            counts = partition_counts(group)
            totals.update(counts)
            expected.update({f"{name}_{key}": value for key, value in counts.items()})
            for view in VIEWS:
                count = group["per_view"][view]["view_logs"]
                expected[f"{name}_{view}_logs"] = count
                if name == "available":
                    available_files[view] += group["per_view"][view]["files"]
                    available_bytes[view] += group["per_view"][view]["bytes"]
                else:
                    require(count == len(observed[label, view]), "scenario inspected scope disagrees with log inventory")
        common = observed[label, "normal_view"] & observed[label, "perturbated_view"]
        require(scenario["inspected"]["both_views"] == len(common)
                and scenario["inspected"]["view_specific_logs"] <= scenario["available"]["view_specific_logs"],
                "invalid inspected view intersection")
        require(all(source_csv[field] == csv_text(value) for field, value in expected.items())
                and source_csv["official_split_missing_reason"], "scenario CSV does not match pool JSON")
    require(set(label for label, *_ in scoped) <= seen, "inspected log outside release path grouping")
    for group, totals in ((available, summaries["available"]), (inspected, summaries["inspected"])):
        require(partition_counts(group) == totals, "scenario sums differ from pool totals")
    require(all(available_files[view] == available["per_view"][view]["files"] and
                available_bytes[view] == available["per_view"][view]["bytes"] for view in VIEWS)
            and sum(available_files.values()) + len(available["non_log_files"]) == available["all_tree_files"]
            and sum(available_bytes.values()) + sum(row["bytes"] for row in available["non_log_files"]) == available["all_tree_bytes"],
            "scenario file or byte accounting differs from the frozen tree")
    require((available["logical_logs"], available["view_specific_logs"], inspected["logical_logs"],
             inspected["view_specific_logs"], len(scoped)) == (8800, 17600, 9, 10, 10), "unexpected retained denominators")
    require(sum(streams.values()) == inspected["metadata_stream_files_inspected_w1"] and all(
        streams[view] == inspected["per_view"][view]["metadata_stream_files_inspected"] for view in VIEWS),
        "inspected stream scope differs from metadata ledger")
    return scoped


def release_lock(lock, pool):
    require(lock["dataset_revision"] == REVISION, "wrong revision in source lock")
    held = {}
    for entry in lock["held_payloads_rehashed_against_w1_and_phase4"]:
        path = safe_relative(entry["path"])
        require(path not in held and integer(entry["bytes"]), "invalid held file size or duplicate")
        digest_text(entry["sha256"])
        if entry["hash_verified_against_source"]:
            require(entry["sha256"] == entry["source_sha256"], "held source SHA is inconsistent")
        else:
            require(entry["source_sha256"] is None, "unverified held source hash should be null")
        held[path] = entry
    scope = pool["inspected_pool"]
    require(len(held) == scope["held_files_sha256_verified_now"] and
            sum(x["bytes"] for x in held.values()) == scope["held_bytes_sha256_verified_now"] and
            sum(x["hash_verified_against_source"] for x in held.values()) == scope["release_lfs_files_matched"],
            "held-file lock and inspected accounting disagree")
    files = lock["files"]
    for path, entry in files.items():
        safe_relative(path)
        digest_text(entry["sha256"])
        require(integer(entry["bytes"]), "invalid locked source size")
    return held


def load_locked_w3(lock):
    w3 = INCOMING / "train-features-v02"
    prefix = "TFv6/phase4-local/phase6-wave3/train-features-v02/"
    with directory(w3) as fd:
        files = {path.removeprefix(prefix): row for path, row in lock["files"].items() if path.startswith(prefix)}
        require(set(files) == set(os.listdir(fd)) and len(files) == 7, "W3 provenance input inventory mismatch")
        for name, expected in files.items():
            require(sha256(read_file(fd, name, expected["bytes"])).hexdigest() == expected["sha256"],
                    f"W3 source-lock hash mismatch: {name}")
    anchors, features = load_train(w3, W3_INDEX_SHA)
    comparison = compare_exchange(anchors, features, version_data_anchors()["rows"])
    require(comparison["null_features"] == 120, "W3 feature null count changed")
    return anchors, features


def observation_records(anchors, features, scoped):
    raw = defaultdict(list)
    anchor_scopes = defaultdict(list)
    known_anchors, fields_per_anchor = {}, defaultdict(set)
    for row in anchors:
        scenario, log, view = row["scenario_path_label"], row["log_id"], row["sensor_view"]
        key = anchor_key(row)
        require((scenario, log, view) in scoped and row["logical_log_key"] == f"{scenario}/{log}"
                and key not in known_anchors, "W3 anchor outside inspected population or duplicate")
        optional_unknown(row, ("scene_id", "encounter_id", "actual_scenario_exposure"), "W3 anchor identity or exposure")
        optional_unknown(row["eligibility"], ("approval", "official_training_at_this_anchor"), "W3 anchor eligibility")
        optional_unknown(row["split"], ("release_train_validation",), "W3 official split")
        known_anchors[key] = row
        group = (scenario, view)
        anchor_scopes[group].append(row)
        for sensor in row["sensors"]:
            raw[(*group, "sensor_observed_time_us", sensor["stream"])].append((
                sensor["observed_time_us"], sensor["time_kind"], sensor["missing_reason"], "us", None, None, None
            ))
        for prefix in ("observation_reference_time", "event_reference_time"):
            raw[(*group, "anchor_clock", prefix + "_us")].append((
                row[prefix + "_us"], row[prefix + "_kind"], row.get(prefix + "_missing_reason"), "us", None, None, None
            ))
        mapping = row["map_applicability"]
        header = True if mapping["state"] == "map_header_identity_verified" else None
        raw[(*group, "map_scope", "map_header_identity")].append((
            header, "not_applicable_static" if header else "unknown", None if header else mapping["missing_reason"], None, None, None, None
        ))
        raw[(*group, "map_scope", "map_lane_topology_join")].append((
            mapping["lane_topology_join_verified"], "unknown", mapping["missing_reason"], None, None, None, None
        ))
    for row in features:
        key = anchor_key(row)
        seed = known_anchors[key]
        field = row["feature_id"]
        require(row["logical_log_key"] == seed["logical_log_key"] and row["scenario_path_label"] == seed["scenario_path_label"]
                and field not in fields_per_anchor[key], "W3 feature identity differs from its anchor")
        fields_per_anchor[key].add(field)
        group = (row["scenario_path_label"], row["sensor_view"])
        raw[(*group, "feature", field)].append((row["value"], row["time_kind"], row["missing_reason"], row["unit"],
                                              row["coordinate_frame"], row["axis"], row["feature_group"]))
    return raw, anchor_scopes


def coverage_counts(samples):
    valids = sum(value is not None for value, *_ in samples)
    reasons = Counter(reason for value, _, reason, *_ in samples if value is None)
    clocks = Counter(kind for _, kind, *_ in samples)
    require(all(reason for reason in reasons) and set(clocks) <= set(TIME_KINDS), "W3 field lacks missing/time disposition")
    unit, frame, axis, feature_group = samples[0][3:]
    require(all(item[3:] == (unit, frame, axis, feature_group) for item in samples), "W3 field contract differs within scope")
    return {"denominator": len(samples), "valid": valids, "missing": len(samples) - valids,
            "unit": unit, "coordinate_frame": frame, "axis": axis, "feature_group": feature_group,
            "time_kind": {key: clocks[key] for key in TIME_KINDS}, "missing_reasons": dict(reasons)}


def validate_coverage(pool, coverage, rows, anchors, features, scoped):
    require(coverage["schema_version"] == POOL_SCHEMA, "unexpected W3 coverage schema")
    raw, anchor_scopes = observation_records(anchors, features, scoped)
    keys = ("scenario_path_label", "sensor_view", "field_kind", "field")
    csv_index = {tuple(row[field] for field in keys): row for row in rows}
    require(len(raw) == len(csv_index) == len(rows) == 256, "W3 field inventory mismatch")
    seen, scope_seen = set(), set()
    for scope in coverage["scopes"]:
        group = (scope["scenario_path_label"], scope["sensor_view"])
        require(group not in scope_seen and group in anchor_scopes, "invalid W3 coverage scope")
        scope_seen.add(group)
        series = anchor_scopes[group]
        require(scope["sampled_camera_anchors"] == len(series) and scope["logical_logs"] == scope["view_specific_logs"] ==
                len({row["log_id"] for row in series}), "W3 coverage scope totals differ from anchors")
        for source in scope["fields"]:
            key = (*group, source["field_kind"], source["field"])
            require(key in raw and key not in seen, "invalid W3 coverage field identity")
            seen.add(key)
            expected = coverage_counts(raw[key])
            normalized = {**{name: source.get(name) for name in expected},
                          "time_kind": {kind: source["time_kind"].get(kind, 0) for kind in TIME_KINDS}}
            require(set(source["time_kind"]) <= set(TIME_KINDS) and expected == normalized,
                    f"W3 coverage differs from source rows: {key}")
            csv_row = csv_index[key]
            expected_csv = {k: v for k, v in expected.items() if k not in ("missing_reasons", "time_kind")}
            require(csv_row["dataset_revision"] == REVISION
                    and all(csv_row[name] == csv_text(value) for name, value in (expected_csv | expected["time_kind"]).items())
                    and json_object(csv_row["missing_reasons_json"].encode()) == expected["missing_reasons"],
                    f"W3 coverage CSV differs from source rows: {key}")
    require(seen == raw.keys() and scope_seen == anchor_scopes.keys(), "W3 coverage dropped a field or scope")
    metrics = pool["w3_measurement"]
    optional_unknown(metrics, ("encounters", "episodes", "source_event_exposures"), "W3 encounter or exposure")
    sensor_totals = None
    for tag, kind, valid, missing, denominator in (
        ("feature", "feature", "valid_features", "missing_features", "feature_rows"),
        ("sensor", "sensor_observed_time_us", "valid_sensor_timestamps", "missing_sensor_timestamps", "sensor_timestamp_rows"),
    ):
        counts = [coverage_counts(samples) for key, samples in raw.items() if key[2] == kind]
        totals = {name: sum(row[field] for row in counts) for name, field in
                  ((valid, "valid"), (missing, "missing"), (denominator, "denominator"))}
        if tag == "sensor":
            missing_count = sum(metrics["sensor_missing_reasons"].values())
            require(totals == {denominator: metrics[denominator], missing: missing_count,
                               valid: metrics[denominator] - missing_count}, "W3 sensor validity totals mismatch")
            sensor_totals = totals
        else:
            require(all(metrics[name] == value for name, value in totals.items()), "W3 feature validity totals mismatch")
        kind_total, reasons = Counter(), Counter()
        for row in counts:
            kind_total.update({name: row["time_kind"][name] for name in TIME_KINDS[:3]})
            reasons.update(row["missing_reasons"])
        require(kind_total == metrics[tag + "_time_kind"] and reasons == metrics[tag + "_missing_reasons"],
                "W3 field time or missing-reason totals mismatch")
    distinct = Counter((row["logical_log_key"], row["anchor_us"]) for row in anchors)
    require(metrics["view_specific_sampled_camera_anchors"] == len(anchors)
            and metrics["unique_log_and_observed_time_keys"] == len(distinct)
            and metrics["paired_keys_with_two_separate_observations"] == sum(n == 2 for n in distinct.values())
            and metrics["event_reference_null_anchors"] == sum(row["event_reference_time_us"] is None for row in anchors)
            and metrics["use_for_population_rate_estimate"] is False, "W3 sampling scope mismatch")
    require(all(sum(len(series) for (label, _), series in anchor_scopes.items() if label == item["scenario_path_label"])
                == item["sampled_w3_camera_anchors"] for item in pool["scenarios"]), "W3 scenario anchor counts do not reconcile")
    return sensor_totals


def check_local_source(relative, expected, data_root):
    path = data_root / safe_relative(relative)
    require(path.resolve() == path, "unsafe local LEAD source path")
    if not path.is_file():
        return {"expected": expected, "state": "NOT_HELD_ON_DATA", "actual_sha256": None, "actual_bytes": None}
    with directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode), "LEAD source is not a regular file")
            digest = sha256()
            for part in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(part)
    actual = digest.hexdigest()
    return {"expected": expected, "state": "MATCH" if (actual, info.st_size) == (expected["sha256"], expected["bytes"])
            else "MISMATCH", "actual_sha256": actual, "actual_bytes": info.st_size}


def w3_sources(anchors, features, held):
    sources_by_anchor = defaultdict(set)
    for rows, evidence in ((anchors, lambda row: [row["source"], row["map_applicability"].get("source"),
                                                  *(sensor.get("source") for sensor in row["sensors"])]),
                           (features, lambda row: row["source"])):
        for row in rows:
            key = anchor_key(row)
            for source in evidence(row):
                if source is None:
                    continue
                path = safe_relative(source["source_path"])
                require(path in held and held[path]["hash_verified_against_source"]
                        and source["source_sha256"] == held[path]["sha256"], "W3 observation is outside held lock")
                sources_by_anchor[key].add(path)
    return sources_by_anchor


def exact_observations(anchors, checks, data):
    import pyarrow as pa

    observations = {}
    by_path = defaultdict(list)
    for row in anchors:
        by_path[row["source_path"]].append(row)
    for path, rows in by_path.items():
        require(all(row["source_path"] == f"logs/{row['sensor_view']}/{row['logical_log_key']}/sync.arrow" for row in rows),
                "W3 anchor claims a different sync path")
        if checks[path]["state"] != "MATCH":
            observations.update((anchor_key(row), checks[path]["state"]) for row in rows)
            continue
        with pa.memory_map(str(data / path)) as source:
            table = pa.ipc.open_file(source).read_all()
            for row in rows:
                index = row["arrow_row"]
                found = (integer(index) and index < len(table) and row["anchor_us"] == table["sync.timestamp_us"][index].as_py()
                         and row["sync_uuid"] == str(table["sync.uuid"][index].as_py()))
                observations[anchor_key(row)] = "EXACT_ARROW_ROW" if found else "IDENTITY_MISMATCH"
    return observations


def make_catalog(anchors, features, held):
    sources_by_anchor = w3_sources(anchors, features, held)
    data = PROJECT_ROOT / "Lead_Data"
    require(data.resolve(strict=True) == data and data.is_dir(), "LEAD data root is outside approved scope")
    paths = sorted(set().union(*sources_by_anchor.values()))
    checks = {path: check_local_source(path, {key: held[path][key] for key in ("sha256", "bytes")}, data) for path in paths}
    observations = exact_observations(anchors, checks, data)
    rows_by_anchor = defaultdict(list)
    for item in features:
        rows_by_anchor[anchor_key(item)].append({key: item[key] for key in (
            "feature_group", "feature_id", "value", "unit", "coordinate_frame", "axis", "time_kind",
            "feature_time_us", "missing_reason", "source",
        )})
    catalog = []
    for row in anchors:
        key = anchor_key(row)
        features = sorted(rows_by_anchor[key], key=lambda item: item["feature_id"])
        files = {path: checks[path]["state"] for path in sorted(sources_by_anchor[key])}
        for feature in features:
            statuses = {files[source["source_path"]] for source in feature["source"]}
            feature["local_evidence_state"] = ("ALL_SOURCES_MATCH" if statuses == {"MATCH"} else
                                               "NO_SOURCE_RECORDED" if not statuses else "SOURCE_UNAVAILABLE_OR_MISMATCH")
        catalog.append({key: row[key] for key in (
            "dataset_repository", "dataset_revision", "feature_definition_version", "log_id", "logical_log_key", "sensor_view", "anchor_us",
            "source_path", "source_sha256", "arrow_row", "sync_uuid", "split", "eligibility", "scene_id", "scene_id_missing_reason",
            "encounter_id", "encounter_missing_reason", "actual_scenario_exposure", "actual_scenario_exposure_missing_reason",
            "event_reference_time_us", "event_reference_time_missing_reason", "observation_reference_time_us",
        )} | {
            "status": "INSPECTED_REFERENCE_ONLY", "source_role": "lead_metadata_reference", "eligible_for_learning": None,
            "context": {"scenario_path_label": row["scenario_path_label"], "path_label_basis": "official dataset path",
                        "actual_interaction": None, "mapping_state": "INSUFFICIENT_METADATA"},
            "required_behavior": {"value": None, "reason": "no_authoritative_research_behavior_annotation"},
            "observed_behavior": {"value": None, "reason": "commands are recorded; the maneuver was not classified"},
            "features": features, "local_source_files": files, "local_sync_observation": observations[key],
            "retrievable": observations[key] == "EXACT_ARROW_ROW", "ranking_event_basis": "unconfirmed",
        })
    return catalog, checks


def verify_pool():
    _, files, receipt = read_receipt()
    pool = json_object(files["pool-provenance.json"])
    lock = json_object(files["source-lock.json"])
    scoped = validate_partitions(pool, csv_rows(files["scenario-pool.csv"]))
    held = release_lock(lock, pool)
    anchors, features = load_locked_w3(lock)
    sensor_counts = validate_coverage(pool, json_object(files["w3-field-coverage.json"]),
                                      csv_rows(files["w3-field-coverage.csv"]), anchors, features, scoped)
    catalog, checks = make_catalog(anchors, features, held)
    availability, inspected, measurements = (pool[key] for key in ("available_pool", "inspected_pool", "w3_measurement"))
    report = {
        "receipt": receipt, "dataset_repository": REVISION_REPOSITORY, "dataset_revision": REVISION,
        "pool_sampling_unit": "logical_log_path_group",
        "release_snapshot_basis": "TRAIN frozen path inventory; DATA reconciled delivered denominators and source lock, not an independent release listing",
        "available": {**partition_counts(availability), "scenario_path_groups": availability["scenarios"],
                      "frozen_listed_files": availability["all_tree_files"], "release_scene_ids_or_episodes": None},
        "inspected": {**partition_counts(inspected), "scenario_path_groups": inspected["logical_log_scenarios_inspected"],
                      "metadata_streams_examined_by_train": inspected["metadata_stream_files_inspected_w1"],
                      "map_headers_examined_by_train": inspected["map_headers_inspected_w1"],
                      "held_files_reported_by_train": inspected["held_files_sha256_verified_now"],
                      "held_release_lfs_matches_reported_by_train": inspected["release_lfs_files_matched"],
                      "verified_exposures": None},
        "w3_measurement": {**measurements, **sensor_counts},
        "local_evidence_file_states": dict(Counter(item["state"] for item in checks.values())),
        "local_evidence_rehashed_bytes": sum(item["actual_bytes"] or 0 for item in checks.values()),
        "local_sync_anchor_states": dict(Counter(row["local_sync_observation"] for row in catalog)),
        "official_training_eligibility": pool["release_eligibility"]["eligible_training_pool"],
        "official_release_split": pool["release_eligibility"]["official_fixed_release_train_validation"],
        "research_statistics": {"state": "NOT_COMPUTED", "reason": "no verified real SIM Pilot exposure ledger"},
    }
    return report, catalog, checks, files


def reference_by_scenario(catalog, path_label):
    matches = [row for row in catalog if row["context"]["scenario_path_label"] == path_label and row["retrievable"]]
    groups = {row["logical_log_key"] for row in matches}
    return {"status": "INSPECTED_REFERENCE_ONLY", "scenario_path_label": path_label, "logical_logs": len(groups),
            "view_anchors": len(matches), "scenes": None, "encounters": None, "eligibility": "unknown", "rows": matches}


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def export_pool(output_name, report, catalog, checks, files):
    require(isinstance(output_name, str) and PATH_PART.fullmatch(output_name), "invalid W5 output name")
    require(WAVE5.resolve() == WAVE5, "W5 output directory is not canonical")
    WAVE5.mkdir(mode=0o700, exist_ok=True)
    folder = WAVE5 / output_name
    folder.mkdir(mode=0o700)
    outputs = {
        "pool-evidence.json": json_bytes(report), "local-source-verification.json": json_bytes(checks),
        "scenario-denominators.csv": files["scenario-pool.csv"], "w3-field-coverage.csv": files["w3-field-coverage.csv"],
        "lead-reference-catalog.jsonl": b"".join((json.dumps(row, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode()
                                                 for row in catalog),
        "lead-official-eligible.json": json_bytes({"status": "UNKNOWN", "eligible_log_count": None, "eligible_scene_count": None,
                                                     "verified_listing": [], "reason": report["official_training_eligibility"]["reason"]}),
    }
    for name, data in {**outputs, "SHA256SUMS": "".join(f"{sha256(data).hexdigest()}  {name}\n" for name, data in outputs.items()).encode()}.items():
        with (folder / name).open("xb") as stream:
            stream.write(data)
    return folder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-name", help="new export directory under the isolated W5 folder")
    parser.add_argument("--reference-scenario", help="filter confirmed metadata rows by exact source path label")
    args = parser.parse_args()
    try:
        report, catalog, checks, files = verify_pool()
        if args.output_name:
            report = {**report, "export": str(export_pool(args.output_name, report, catalog, checks, files))}
        if args.reference_scenario:
            report = reference_by_scenario(catalog, args.reference_scenario)
        print(json_bytes(report).decode(), end="")
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(1, f"LEAD provenance verification failed: {error}\n")


if __name__ == "__main__":
    main()
