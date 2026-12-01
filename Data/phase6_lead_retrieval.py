"""Resolve fixed TRAIN alternatives to release Logs and archived observation evidence."""

from collections import defaultdict
from csv import DictReader
import gzip
from io import BytesIO, StringIO
import re

from phase6_ingest import integer, json_object, require

LEAD = "49565fcf35fd02b03c322a5ab560631b9c706a53"
VIEWS = ("normal_view", "perturbated_view")
SOURCES = {
    "inventory": ("train-lead-inventory-49565fcf/logs.jsonl.gz", "bd9c83966025da1d2d27b526827b8f7959fe82e1ebea1aa43aa2c33a92a49193"),
    "held_anchors": ("train-local-search-features-v02/anchors.jsonl", "f857093d076bafd2bfa08245f92f438c1faee9c14a52a05dd355bef346471c2c"),
    "held_lock": ("train-local-search-features-v02/source-lock.json", "a8134dde4cba2f948d71104b02cdeeae806dd0afa3042e5f58d7dfcd5e286956"),
    "pilot_anchors": ("train-pilot-metadata-minimal/anchors.jsonl", "0ad27ef1741fd2f59438dad3ea58ef326a8aff75c844bd59683ec8c1254ee069"),
    "pilot_lock": ("train-pilot-metadata-minimal/acquired-files.csv", "c17ccb8e6f6746a3aeb93e6a9d4cf785393587667b75708db065b28e75b23f69"),
}
INSPECTED = "existing_arrow_rows_rechecked"
LISTED = "inventory_path_only"
NONE = "no_exact_path"
CLOCK = "LEAD sync.timestamp_us"
MODALITIES = {"sync", "ego_state_se3", "box_detections_se3"}
UNVERIFIED = ("event_reference_time_us", "distance_range_m", "speed_range_mps", "official_train_split", "dev10_nonoverlap")


def inventory(raw):
    logs = defaultdict(dict)
    with gzip.GzipFile(fileobj=BytesIO(raw)) as source:
        for index in range(17_600):
            line = source.readline(4097)
            require(0 < len(line) <= 4096 and line.endswith(b"\n"), f"LEAD 목록 행 누락 또는 크기 초과 {index}")
            row = json_object(line)
            kind, log_id, view = (row[key] for key in ("scenario_path_label", "log", "view"))
            require(row["revision"] == LEAD and view in VIEWS and all(
                isinstance(value, str) and re.fullmatch(r"[\w.-]+", value) and value not in (".", "..")
                for value in (kind, log_id)), "LEAD 목록 리비전 또는 Log·View 불일치")
            key = f"{kind}/{log_id}"
            require(view not in logs[key] and row["source_path"] == f"logs/{view}/{key}",
                    "LEAD 목록 Log·View 경로 중복 또는 불일치")
            logs[key][view] = {"path": row["source_path"], "town": row["town_from_log_name"]}
        require(source.read(1) == b"" and len(logs) == 8_800
                and all(views.keys() == set(VIEWS) for views in logs.values()), "LEAD 목록 분모 불일치")
    return logs


def held_files(raw):
    data = json_object(raw)
    require(data["dataset_revision"] == LEAD, "LEAD 보유 파일 리비전 불일치")
    return {key: (row["bytes"], row["sha256"]) for key, row in data["actual_held_raw"].items()
            if row.get("phase4_verified") is True}


def pilot_files(raw):
    output = {}
    for row in DictReader(StringIO(raw.decode())):
        require(row["state"] == "verified" and row["source_path"] not in output
                and row["received_bytes"] == row["expected_bytes"] and row["verified_sha256"] == row["expected_sha256"],
                "LEAD Pilot 파일 검증 영수증 불일치")
        output[row["source_path"]] = (int(row["received_bytes"]), row["verified_sha256"])
    return output


def anchor_index(raw):
    output = {}
    for line in raw.splitlines():
        item = json_object(line)
        key = (item["logical_log_key"], item["sensor_view"], item["anchor_us"])
        require(item["dataset_revision"] == LEAD and integer(key[2]) and key not in output,
                "LEAD 보관 관측 표본 리비전 또는 키 중복")
        output[key] = item
    return output


def checked_anchor(anchor, reference, sync_path, sync_digest):
    time = anchor["observation_reference_time_us"]
    row = anchor["sync_row"]
    require(reference is not None and integer(time) and integer(row) and anchor["observation_clock_origin"] == CLOCK
            and anchor["event_reference_time_us"] is reference["event_reference_time_us"] is None
            and reference["scene_id"] is reference["encounter_id"] is None
            and reference["observation_reference_time_us"] == time and reference["sync_uuid"] == anchor["sync_uuid"],
            "LEAD 관측 앵커 시각 또는 원본 표본 불일치")
    clock = reference["observation_reference_time_source"]
    require(reference["observation_reference_time_kind"] == "actual"
            and (clock["source_path"], clock["source_sha256"], clock["observed_time_us"], clock["arrow_row"], clock["sync_uuid"])
            == (sync_path, sync_digest, time, row, anchor["sync_uuid"]), "LEAD sync 원본 파일 또는 앵커 행 불일치")
    return {"observation_time_us": time, "clock": CLOCK}


def checked_metadata(item, view_path, metadata, receipts):
    key = item["sample_logical_key"]
    require(metadata is not None and (metadata["logical_log_key"], metadata["view"]) == (key, VIEWS[0]),
            "LEAD 보관 관측의 Log 또는 View 불일치")
    receipt = receipts.get(metadata["prior_anchor_source"])
    require(receipt is not None, "LEAD 관측 앵커 출처 누락")
    anchors, files = receipt
    source_files = metadata["source_files"]
    require(MODALITIES <= source_files.keys() <= MODALITIES | {"custom.driving_meta"}, "LEAD 메타데이터 범위 불일치")
    verified = []
    for stream, info in source_files.items():
        path = f"{view_path}/{stream}.arrow"
        require(info["official_source_path"] == path and (info["bytes"], info["sha256"]) == files.get(path),
                "LEAD 관측 메타데이터 파일과 영수증 불일치")
        verified.append({"stream": stream, "bytes": info["bytes"], "sha256": info["sha256"]})
    observed = []
    for anchor in metadata["observation_anchors"]:
        ref = anchors.get((key, VIEWS[0], anchor["observation_reference_time_us"]))
        observed.append(checked_anchor(anchor, ref, f"{view_path}/sync.arrow", source_files["sync"]["sha256"]))
    require(len(observed) == item["checked_observation_anchors"] == 2
            and len({row["observation_time_us"] for row in observed}) == len(observed), "LEAD 확인 관측 수 또는 앵커 중복")
    return {"metadata_status": "verified_archived_observations", "files": verified, "observations": observed}


def comparison(item):
    missing = item["missing_reasons"]
    require(all(item[key] is None and isinstance(missing[key], str) and missing[key].strip() for key in UNVERIFIED),
            "LEAD 미확정 비교 또는 결측 사유 불일치")
    return {**dict.fromkeys(UNVERIFIED), "scene_id": None, "encounter_id": None,
            "missing_reasons": {**{key: missing[key] for key in UNVERIFIED},
                                "scene_id": "공식 Scene ID를 확인하지 못했습니다.",
                                "encounter_id": missing["independent_episode_count"]}}


def candidate_reference(item, logs, metadata, receipts):
    kind, key, inspection = (item[name] for name in ("candidate_type", "sample_logical_key", "sample_inspection"))
    require(item["dataset_revision"] == LEAD, "TRAIN 후보 리비전 불일치")
    paths = item["sample_view_paths"]
    if item["retrieval_stage"] == "exact_type":
        require(key is None and inspection == NONE and all(paths.get(view) is None for view in VIEWS)
                and item["checked_observation_anchors"] == 0 and not any(name.startswith(kind + "/") for name in logs),
                "LEAD 정확 유형 0건 참조 불일치")
        return None

    require(isinstance(key, str) and key.partition("/")[0] == kind and key in logs
            and inspection in (LISTED, INSPECTED) and paths.keys() == set(VIEWS),
            "LEAD 대체 후보 Log·유형 또는 View 불일치")
    entry = logs[key]
    require(all(paths[view] == entry[view]["path"] for view in VIEWS), "LEAD 대체 후보 View 경로 불일치")
    require(item["all_towns"]["logical_union"] > 0 and (inspection == INSPECTED) == (metadata is not None)
            and (inspection == INSPECTED or item["checked_observation_anchors"] == 0), "LEAD 목록·메타데이터 범위 불일치")
    viewed = []
    for view in VIEWS:
        detail = (checked_metadata(item, paths[view], metadata, receipts) if inspection == INSPECTED and view == VIEWS[0]
                  else {"metadata_status": "inventory_only", "files": None, "observations": None})
        viewed.append({"view": view, "path": paths[view], **detail})
    return {"logical_log_key": key, "log_id": key.partition("/")[2], "town": entry[VIEWS[0]]["town"], "views": viewed}


def verified_details(data, inputs):
    declared = data["sources"]
    require(data["inventory_view_logs"] == 17_600 and data["inventory_logical_logs"] == 8_800, "TRAIN 공식 목록 분모 불일치")
    require(all(declared[key]["sha256"] == SOURCES[key][1] and declared[key]["bytes"] == len(raw)
                for key, raw in inputs.items()), "TRAIN 보고서와 독립 LEAD 원본 해시 또는 크기 불일치")
    logs = inventory(inputs["inventory"])
    receipts = {"held_anchors": (anchor_index(inputs["held_anchors"]), held_files(inputs["held_lock"])),
                "pilot_anchors": (anchor_index(inputs["pilot_anchors"]), pilot_files(inputs["pilot_lock"]))}
    metadata = data["native_metadata"]
    require(set(metadata) == {item["candidate_type"] for item in data["candidates"] if item["sample_inspection"] == INSPECTED}
            and len(metadata) == 3, "TRAIN 확인 관측의 후보 범위 불일치")
    return [{"dataset_revision": LEAD,
             "reference": candidate_reference(item, logs, metadata.get(item["candidate_type"]), receipts),
             "comparison": comparison(item)} for item in data["candidates"]]
