"""Version the DATA anchor extract and compare a checksum-pinned TRAIN delivery."""

import argparse
from hashlib import sha256
import json
import re

from phase6_ingest import INCOMING, PROJECT_ROOT, digest_text, directory, integer, json_object, read_file, require


DATA_W2 = PROJECT_ROOT / ".phase6-data-w2/official_sample.json"
DATA_W2_SHA = "94a27c1e0966c94cea77983fd45be82ad02e4248afa366de3c1ce927beab4135"
REVISION = "49565fcf35fd02b03c322a5ab560631b9c706a53"
VERSION = "phase6/v0.2"
PAIR_ANCHOR = 12_800_000
VIEWS = {"normal_view", "perturbated_view"}
CHECKSUM_LINE = re.compile(r"([0-9a-f]{64}) [ *]([A-Za-z0-9][A-Za-z0-9_.-]*)\Z")


def version_data_anchors():
    with directory(DATA_W2.parent) as fd:
        raw = read_file(fd, DATA_W2.name)
    require(sha256(raw).hexdigest() == DATA_W2_SHA, "DATA Wave 2 anchor sample changed")
    original = json_object(raw)
    for row in original["rows"]:
        sync = row["source"]["sync"]
        row["schema_version"] = VERSION
        row["observation_reference_time_us"] = row["anchor_us"]
        row["observation_reference_time_kind"] = row["time_kind"]
        row["observation_reference_time_source"] = {
            "source_path": sync["path"], "source_sha256": sync["sha256"],
            "column": ["sync.uuid", "sync.timestamp_us"], "observed_time_us": row["anchor_us"],
            "arrow_row": row["observations"]["sync"]["row_index"],
            "sync_uuid": row["observations"]["sync"]["uuid"],
        }
        row["event_reference_time_us"] = row.pop("reference_time_us")
        row["event_reference_time_kind"] = row.pop("reference_time_kind")
        row["event_reference_time_source"] = None
        reason = row["missing_reason"].pop("reference_time_us")
        row["event_reference_time_missing_reason"] = reason
        row["missing_reason"]["event_reference_time_us"] = reason
    return {**original, "schema_version": VERSION, "data_w2_sha256": DATA_W2_SHA}


def load_train(path, index_sha):
    with directory(path) as fd:
        index = read_file(fd, "SHA256SUMS")
        require(sha256(index).hexdigest() == digest_text(index_sha), "TRAIN SHA256SUMS digest mismatch")
        files = {}
        for line in index.decode("utf-8").splitlines():
            match = CHECKSUM_LINE.fullmatch(line)
            require(match is not None, "invalid TRAIN checksum entry")
            expected, name = match.groups()
            require(name not in files and name != "SHA256SUMS", "duplicate or recursive TRAIN checksum entry")
            payload = read_file(fd, name)
            require(sha256(payload).hexdigest() == expected, f"TRAIN file digest mismatch: {name}")
            files[name] = payload
    expected_names = {"manifest.json", "anchors.jsonl", "features.jsonl", "compatibility-pair.jsonl",
                      "definitions.json", "checks.json"}
    require(files.keys() == expected_names, "TRAIN exchange file inventory mismatch")
    manifest = json_object(files["manifest.json"])
    require(manifest.get("schema_version", manifest.get("schema")) == VERSION, "unsupported TRAIN manifest version")
    require(manifest.get("dataset_revision") == REVISION and manifest.get("dataset_repository") == "ln2697/lead-123d",
            "unexpected TRAIN dataset provenance")
    require(manifest.get("files") == {
        name: {"bytes": len(payload), "sha256": sha256(payload).hexdigest()}
        for name, payload in files.items() if name != "manifest.json"
    }, "TRAIN manifest size or hash differs from received files")
    return tuple([json_object(line) for line in files[name].splitlines()]
                 for name in ("anchors.jsonl", "features.jsonl"))


def anchor_key(row):
    key = (row.get("dataset_revision"), row.get("log_id"), row.get("sensor_view"), row.get("anchor_us"))
    require(key[0] == REVISION and isinstance(key[1], str) and key[1]
            and key[2] in VIEWS and integer(key[3]), "invalid feature anchor identity")
    return key


def with_separate_clocks(row):
    key = anchor_key(row)
    require(row.get("schema_version") == VERSION and "reference_time_us" not in row,
            "expected the v0.2 split-clock feature schema")
    require("observation_reference_time_us" in row and row["observation_reference_time_us"] == key[3]
            and "event_reference_time_us" in row, "missing or mismatched explicit reference times")
    require(row["event_reference_time_us"] is None and row.get("event_reference_time_kind") == "unknown"
            and row.get("event_reference_time_source") is None and row.get("event_reference_time_missing_reason"),
            "the retained TRAIN sample has no event time evidence")
    require(row.get("observation_reference_time_kind") == "actual"
            and isinstance(row.get("observation_reference_time_source"), dict), "TRAIN observation provenance missing")
    observation = row["observation_reference_time_source"]
    require(observation.get("observed_time_us") == key[3] and observation.get("sync_uuid"),
            "invalid TRAIN observation clock evidence")
    validate_source(observation["source_path"], observation["source_sha256"], key[2])
    require(all(field in row for field in ("unit", "axis", "coordinate_frame", "time_kind"))
            and row["time_kind"] in ("actual", "estimated", "unknown"), "TRAIN feature unit or frame metadata missing")
    return key


def validate_source(path, digest, view):
    require(isinstance(path, str) and path.startswith(f"logs/{view}/")
            and "\\" not in path and all(part not in ("", ".", "..") for part in path.split("/")),
            "unsafe or wrong-view TRAIN source path")
    digest_text(digest)


def compare_exchange(train_anchors, train_features, data_anchors):
    require(len(train_anchors) == 30 and len(train_features) == 450, "expected 30 TRAIN anchors and 450 features")
    anchors = {}
    for row in train_anchors:
        key = with_separate_clocks(row)
        require(key not in anchors, "duplicate TRAIN anchor identity")
        validate_source(row.get("source_path"), row.get("source_sha256"), key[2])
        anchors[key] = row
    feature_ids = {key: set() for key in anchors}
    nulls = 0
    for row in train_features:
        key = with_separate_clocks(row)
        require(key in feature_ids and row.get("feature_id"), "TRAIN feature has no matching anchor or identifier")
        ids = feature_ids[key]
        require(row["feature_id"] not in ids, "duplicate TRAIN feature")
        ids.add(row["feature_id"])
        anchor = anchors[key]
        require(row["observation_reference_time_source"] == anchor["observation_reference_time_source"],
                "TRAIN anchor and feature observation source disagree")
        if row.get("source_path") is not None:
            validate_source(row["source_path"], row.get("source_sha256"), key[2])
        else:
            require(row.get("source_sha256") is None and row.get("value") is None,
                    "TRAIN populated feature has no source provenance")
        if row.get("value") is None:
            require("value" in row and row.get("missing_reason"), "TRAIN feature null lacks a reason")
            nulls += 1
        else:
            feature_time = row.get("feature_time_us")
            require(integer(feature_time) and feature_time < row["observation_reference_time_us"],
                    "TRAIN feature reaches or exceeds the pre-observation cutoff")
            require(isinstance(row.get("source"), list) and row["source"], "TRAIN feature has no source observations")
            for source in row["source"]:
                validate_source(source.get("source_path"), source.get("source_sha256"), key[2])
                require(integer(source.get("observed_time_us")) and source["observed_time_us"] <= feature_time,
                        "TRAIN feature input exceeds the feature cutoff")
    require(all(len(ids) == 15 for ids in feature_ids.values()), "TRAIN feature coverage differs across anchors")
    paired = [row for row in data_anchors if row["anchor_us"] == PAIR_ANCHOR]
    require(len(paired) == 2 and {row["sensor_view"] for row in paired} == VIEWS, "DATA pair missing")
    checks = []
    for data in paired:
        key = anchor_key(data)
        train = anchors.get(key)
        require(train is not None, f"missing paired TRAIN anchor {key}")
        require(train["event_reference_time_us"] is None and data["event_reference_time_us"] is None
                and train.get("event_reference_time_missing_reason"), "paired event time needs explicit unknown evidence")
        require(train.get("time_kind") == data["time_kind"] == "actual"
                and train["observation_reference_time_us"] == data["observation_reference_time_us"]
                and all(train["observation_reference_time_source"].get(field) == value
                        for field, value in data["observation_reference_time_source"].items())
                and train.get("sync_uuid") == data["observations"]["sync"]["uuid"]
                and train.get("arrow_row") == data["observations"]["sync"]["row_index"]
                and (train["source_path"], train["source_sha256"]) == (data["source_path"], data["source_sha256"]),
                f"TRAIN and DATA sync evidence differs for {key[2]}")
        sensors = {stream["stream"]: stream for stream in train["sensors"]}
        for field, stream_id in (("ego", "ego_state_se3"), ("front_rgb", "camera.pcam_f0")):
            evidence = data["observations"][field]
            provenance = data["source"][field]
            sensor = sensors.get(stream_id, {})
            source = sensor.get("source", {})
            require(sensor.get("time_kind") == "actual" and sensor.get("indexed_arrow_row") == evidence["row_index"]
                    and sensor.get("observed_time_us") == evidence["timestamp_us"]
                    and source.get("source_path") == provenance["path"]
                    and source.get("source_sha256") == provenance["sha256"],
                    f"TRAIN and DATA {stream_id} evidence differs for {key[2]}")
        checks.append({"sensor_view": key[2], "anchor_us": key[3], "sync_uuid": train["sync_uuid"],
                       "source_path": train["source_path"], "source_sha256": train["source_sha256"],
                       "event_reference_time_us": None, "matched_streams": ["sync", "ego_state_se3", "camera.pcam_f0"]})
    require(len({row["sync_uuid"] for row in checks}) == len(VIEWS), "paired views share a sync UUID")
    return {"schema_version": VERSION, "anchors": len(train_anchors), "features": len(train_features),
            "null_features": nulls, "paired_checks": checks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("emit-data", "compare-train"))
    parser.add_argument("--train-index-sha256")
    args = parser.parse_args()
    try:
        data = version_data_anchors()
        if args.action == "emit-data":
            result = data
        else:
            index_sha = digest_text(args.train_index_sha256)
            anchors, features = load_train(INCOMING / "train-features-v02", index_sha)
            result = {**compare_exchange(anchors, features, data["rows"]), "train_index_sha256": index_sha}
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(1, f"Feature exchange failed: {error}\n")


if __name__ == "__main__":
    main()
