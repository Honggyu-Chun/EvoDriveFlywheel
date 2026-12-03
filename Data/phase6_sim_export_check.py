"""Read-only compatibility check of native SIM CPU export samples."""

import argparse
from contextlib import closing
from fractions import Fraction
from hashlib import sha256
from itertools import zip_longest
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from phase6_ingest import (
    STREAMS, check_frame_clock, digest_text, directory, identifier, integer, json_object,
    observation_index, prediction_index, require, row_id, validate_coordinate_frames, validate_events,
)
from phase6_live import CONTROL_LIMIT, PILOT_BUDGET, SCOPE, TEST, checked_tree, safe_parts, snapshot, source_file
from phase6_live_records import DiskMap, matching_scope, read_json

MANIFEST = "manifest.json"
SCHEMA = "phase6/v0.1"
BUNDLE = "sim_evaluation_attempt/v1"
MANIFEST_LIMIT = 32 * 1024 ** 2
ROW_LIMIT = 2 * 1024 ** 2
EVIDENCE = "phase6-evidence/"
STREAM_PATHS = {kind: f"phase6/{kind}.jsonl" for kind in STREAMS}
ROLES = {
    "run.json": "run_manifest",
    "attempt.json": "attempt_manifest",
    "outcome.json": "evaluator_disposition",
    "official/checkpoint_endpoint.json": "official_evaluator_json",
    "phase6/manifest.json": "producer_manifest",
    "phase6/status.json": "producer_capture_status",
    **{path: f"{kind}_jsonl" for kind, path in STREAM_PATHS.items()},
    EVIDENCE + "status.json": "evidence_capture_status",
    EVIDENCE + "signals.jsonl": "candidate_failure_signals",
    EVIDENCE + "drops.jsonl": "capture_drop_journal",
    EVIDENCE + "clip-jpeg.jsonl": "event_clip_source_index",
    EVIDENCE + "clips.jsonl": "event_clip_pts_index",
    EVIDENCE + "reference.json": "full_reference_summary",
    EVIDENCE + "reference-jpeg.jsonl": "full_reference_source_index",
    EVIDENCE + "reference-pts.jsonl": "full_reference_pts_index",
    EVIDENCE + "reference.mkv": "full_reference_video",
    "phase6-tiers/status.json": "video_tiers_status",
    "phase6-tiers/gaps.jsonl": "video_tiers_gap_journal",
    "phase6-tiers/route-frames.jsonl": "route_overview_source_index",
    "phase6-tiers/route-pts.jsonl": "route_overview_pts_index",
    "phase6-tiers/route.mkv": "route_overview_video",
    "phase6-tiers/calibration.json": "camera_calibration",
    "phase6-tiers/camera-clips.jsonl": "six_camera_event_index",
}
DYNAMIC_ROLES = (
    (re.compile(r"phase6-tiers/route-jpeg/[0-9]+\.jpg"), "route_overview_jpeg"),
    (re.compile(r"phase6-tiers/camera-packs/[a-f0-9]{64}-[0-9]+\.frame"), "six_camera_event_pack"),
    (re.compile(EVIDENCE + r"[a-f0-9]{64}\.mkv"), "event_clip_video"),
    (re.compile(EVIDENCE + r"clip-jpeg/[a-f0-9]{64}-[0-9]+\.frame"), "event_clip_jpeg"),
    (re.compile(EVIDENCE + r"reference-jpeg/[0-9]+\.jpg"), "full_reference_jpeg"),
)
MEDIA_ROLES = {role for _, role in DYNAMIC_ROLES if role.startswith(("event_", "full_"))} | {"full_reference_video"}
CLOCK = ("world_frame", "simulation_time_us", "route_time_us")


def native_role(name):
    safe_parts(name)
    if name in ROLES:
        return ROLES[name]
    for pattern, role in DYNAMIC_ROLES:
        if pattern.fullmatch(name):
            return role
    raise ValueError(f"unsupported native preview path or unconfirmed role: {name}")


def parse_manifest(raw, expected):
    require(len(raw) <= MANIFEST_LIMIT and sha256(raw).hexdigest() == digest_text(expected),
            "native SIM manifest size or SHA-256 mismatch")
    meta = json_object(raw)
    require((meta.get("schema"), meta.get("bundle_type"), meta.get("data_role")) == (SCHEMA, BUNDLE, "evaluation_only"),
            "unsupported native SIM export")
    for field in SCOPE[:-1]:
        identifier(meta.get(field))
    require(integer(meta.get("route_id")) and meta["route_id"] > 0, "invalid native route ID")
    files = meta.get("files")
    require(isinstance(files, dict) and {"run.json", "attempt.json", "outcome.json"} <= files.keys(),
            "native export lacks Run, Attempt or outcome")
    payload = 0
    for path, file in files.items():
        role = native_role(path)
        require(isinstance(file, dict) and file.get("role") == role and integer(file.get("bytes")),
                f"native file role or size mismatch: {path}")
        digest_text(file.get("sha256"))
        payload += file["bytes"]
        require(payload + len(raw) <= PILOT_BUDGET, "native export exceeds Pilot budget")
        require(not path.endswith(".json") or file["bytes"] <= CONTROL_LIMIT, "oversized native control JSON")
    require(integer(meta.get("payload_bytes")) and meta["payload_bytes"] == payload, "native payload byte count mismatch")
    return meta


def manifest(raw, expected):
    meta = parse_manifest(raw, expected)
    require(meta.get("source_kind") == TEST, "native preview accepts CPU contract fixtures only")
    require("video_tiers" not in meta and "video_tiers" not in meta["profile"], "use the frozen video tiers verifier")
    stats = meta.get("statistics")
    require(isinstance(stats, dict) and stats.get("official_basis") == TEST and stats.get("final_exclusion_reason") == TEST
            and all(stats.get(flag) is False for flag in ("expert_eligible", "final_statistics_eligible", "official_route_result_eligible")),
            "CPU export cannot enter Expert or research results")
    return meta


def matched_file(files, name, entry):
    require(name in files and isinstance(entry, dict)
            and all(files[name][key] == entry.get(key) for key in ("sha256", "bytes")),
            f"native file reference disagrees with the envelope: {name}")


def check_identity(root, meta, scope):
    run, attempt, outcome = (read_json(root / path) for path in ("run.json", "attempt.json", "outcome.json"))
    require(run.get("run_id") == attempt.get("run_id") == scope["evaluation_batch_id"]
            and run.get("source_kind") == TEST and run.get("data_role") == "evaluation_only"
            and scope["route_id"] in run.get("route_ids", []) and matching_scope(attempt, scope),
            "native Run, Attempt, Route or provenance mismatch")
    official = "official/checkpoint_endpoint.json"
    state = meta["official"]["state"]
    require((official in meta["files"]) == (state == "present"), "official artifact state mismatch")
    if state == "present":
        matched_file(meta["files"], official, outcome.get("official_artifact"))
        records = read_json(root / official).get("_checkpoint", {}).get("records")
        record = outcome.get("official_record")
        require(isinstance(record, dict) and records == [record]
                and re.fullmatch(rf"RouteScenario_{scope['route_id']}_rep[0-9]+", record.get("route_id", "")),
                "official outcome does not match original Attempt record")
    return outcome["state"]


def rows(path):
    with path.open("rb") as stream:
        while raw := stream.readline(ROW_LIMIT + 1):
            require(len(raw) <= ROW_LIMIT, f"oversized native JSONL record: {path.name}")
            yield json_object(raw)


def check_telemetry(root, meta, scope, db):
    capture = read_json(root / "phase6/manifest.json")
    status = read_json(root / "phase6/status.json")
    telemetry, files = meta["telemetry"], meta["files"]
    require(matching_scope(capture, scope) and capture.get("schema") == SCHEMA and capture.get("source_kind") == TEST
            and capture.get("data_role") == "evaluation_only"
            and capture.get("capture_state") == status.get("state") == telemetry.get("state"),
            "native telemetry provenance, identity or state mismatch")
    require(capture["files"].keys() == {Path(path).name for path in STREAM_PATHS.values() if path in files},
            "native inner and outer telemetry inventories differ")
    validate_coordinate_frames(capture)

    def telemetry_rows(kind):
        path = STREAM_PATHS[kind]
        state, count = telemetry["streams"][kind], telemetry["records"][kind]
        require(integer(count) and state in ("present", "no_records")
                and (state == "present") == (path in files) == (count > 0),
                f"native telemetry stream presence/count mismatch: {kind}")
        actual = 0
        if path in files:
            matched_file(files, path, capture["files"][Path(path).name])
            for row in rows(root / path):
                require(row.get("schema") == SCHEMA and matching_scope(row, scope),
                        f"cross Run, Attempt or Route: {path}")
                actual += 1
                yield row
        require(actual == count, f"native telemetry row count mismatch: {kind}")

    frames = DiskMap(db, "world", (*CLOCK, "observation_id"))
    observations = DiskMap(db, "observation", ("world_frame",))
    predictions = DiskMap(db, "prediction", ("world_frame", "generated_simulation_time_us"))
    observation_index(telemetry_rows("observations"), frames=frames, observations=observations)
    prediction_index(telemetry_rows("predictions"), frames, observations, predictions=predictions)
    validate_events(telemetry_rows("exposures"), telemetry_rows("official_events"), frames,
                    seen_exposures=DiskMap(db, "exposure"), events=DiskMap(db, "event", ("revision", "first_seen_world_frame")))
    applications = check_control_identity(telemetry_rows("controls"), frames, predictions, db)
    return frames, applications


def check_control_identity(controls, frames, predictions, db):
    # The CPU preview's references lack provenance required by the full DATA validator.
    generated, applied = (DiskMap(db, kind) for kind in ("generated", "applied"))
    for row in controls:
        kind, control_id, frame = row.get("record_kind"), row_id(row.get("control_id")), row.get("world_frame")
        require(kind in ("generated", "applied"), "unknown native control kind")
        timestamp = check_frame_clock(row, frames, kind + "_")
        reference = row.get("reference")
        pred = reference.get("prediction_id") if reference is not None else None
        require(pred is None or (row_id(pred) in predictions and predictions[pred]["world_frame"] <= frame),
                "native control references an unavailable Prediction")
        if kind == "generated":
            require(control_id not in generated, "duplicate native Control generation")
            generated[control_id] = {"frame": frame, "reference": reference}
        else:
            original = generated.get(control_id)
            key = (frame, control_id)
            require(original is not None and original["frame"] <= frame and original["reference"] == reference
                    and key not in applied and "prediction_id" in row and row["prediction_id"] == pred,
                    "native applied Control or Prediction identity mismatch")
            if pred is not None:
                age = timestamp[0] - predictions[pred]["generated_simulation_time_us"]
                require(row["prediction_age_us"] == age and row["prediction_fresh"] is (age == 0),
                        "native applied Prediction age or freshness mismatch")
            applied[key] = pred
    return applied


def check_video(root, files, video, timeline, jpeg_dir, jpeg_role, frames, applications, checked):
    import av

    video_path = EVIDENCE + video["path"]
    matched_file(files, video_path, video)
    require(files[video_path]["role"] in ("event_clip_video", "full_reference_video") and video_path not in checked,
            "invalid or duplicate native video reference")
    base = Fraction(video["time_base"])
    count, previous = 0, (-1, -1)
    with av.open(str(root / video_path)) as container:
        require("matroska" in container.format.name.split(",") and len(container.streams.video) == 1
                and container.streams.video[0].codec_context.name == "mjpeg", "unexpected native media format")
        packets = (packet for packet in container.demux(video=0) if packet.size)
        for packet, row in zip_longest(packets, timeline):
            require(packet is not None and row is not None, "native video and timeline lengths differ")
            pts, frame = row.get("pts"), row.get("world_frame")
            require(integer(pts) and integer(frame) and pts > previous[0] and frame > previous[1]
                    and Fraction(row["pts_time_base"]) == base == packet.time_base and pts == packet.pts,
                    "native encoded PTS or frame order mismatch")
            jpeg_path = EVIDENCE + jpeg_dir + "/" + row["path"]
            matched_file(files, jpeg_path, row)
            require(files[jpeg_path]["role"] == jpeg_role and jpeg_path not in checked
                    and sha256(bytes(packet)).hexdigest() == row["sha256"], "native packet does not match its captured JPEG")
            capture = row.get("capture", {})
            observed = frames.get(frame)
            require(observed is not None and all(row.get(key) == observed[key] for key in CLOCK)
                    and capture.get("observation_id") == observed["observation_id"]
                    and pts * base * 1_000_000 == row["simulation_time_us"] - video["simulation_origin_us"],
                    "native PTS World Frame, observation or clock mismatch")
            applied = capture.get("applied_control")
            if applied is not None:
                key = (frame, applied.get("control_id"))
                require(key in applications and "prediction_id" in applied and applications[key] == applied["prediction_id"],
                        "native video references the wrong applied Control or Prediction")
            checked.add(jpeg_path)
            previous = (pts, frame)
            count += 1
    require(count > 0 and count == video["frames"], "native video frame count mismatch")
    checked.add(video_path)
    return count


def check_media(root, meta, scope, frames, applications, db):
    files, evidence = meta["files"], meta["evidence"]
    counts, checked = {}, set()
    if evidence["state"] == "not_requested":
        require(not any(path.startswith(EVIDENCE) for path in files)
                and evidence["clip_media"] == evidence["full_reference"] == "not_requested",
                "native no-media disposition has evidence files")
        return counts
    status = read_json(root / (EVIDENCE + "status.json"))
    require(matching_scope(status, scope) and status.get("data_role") == "evaluation_only"
            and status.get("schema") == "phase6/evidence-v1" and status.get("state") == evidence["state"],
            "native evidence scope or state mismatch")
    base = root / EVIDENCE
    signals = DiskMap(db, "signal")
    for row in rows(base / "signals.jsonl"):
        source = row["source"]
        check_frame_clock(source, frames)
        require(row["route_time_us"] == source["route_time_us"], "native signal clock mismatch")
        key = (row["event_id"], row["phase"])
        require(key not in signals, "duplicate native signal")
        signals[key] = row
    for clip in rows(base / "clips.jsonl"):
        signal = clip["signal"]
        require(signals.get((clip["event_id"], signal["phase"])) == signal
                and clip["video"]["path"] == clip["clip_id"] + ".mkv", "native clip does not match event signal")
        counts[clip["video"]["path"]] = check_video(root, files, clip["video"], clip["pts"], "clip-jpeg",
                                                    "event_clip_jpeg", frames, applications, checked)
    require(len(counts) == evidence["published_clip_rows"], "native published clip count mismatch")
    if EVIDENCE + "reference.json" in files:
        reference = read_json(base / "reference.json")
        require(reference["pts_index"] == "reference-pts.jsonl" and reference["video"]["path"] == "reference.mkv",
                "native reference video or PTS path mismatch")
        counts["reference.mkv"] = check_video(root, files, reference["video"], rows(base / "reference-pts.jsonl"),
                                               "reference-jpeg", "full_reference_jpeg", frames, applications, checked)
        require(counts["reference.mkv"] == reference["captured_frames"] == evidence["reference_frames"],
                "native reference frame count mismatch")
    require(checked == {path for path, file in files.items() if file["role"] in MEDIA_ROLES},
            "unlinked native video or JPEG")
    return counts


def check(source, expected, scratch):
    with directory(source) as parent, source_file(parent, MANIFEST) as (stream, info):
        require(info.st_size <= MANIFEST_LIMIT, "oversized native manifest")
        meta = manifest(stream.read(MANIFEST_LIMIT + 1), expected)
    checked_tree(source, meta["files"], manifest_name=MANIFEST)
    scope = {key: meta[key] for key in SCOPE}
    with directory(scratch), TemporaryDirectory(dir=scratch, prefix="sim-native-check-") as temp:
        bundle = Path(temp) / "bundle"
        snapshot(meta["files"], source, bundle)
        outcome = check_identity(bundle, meta, scope)
        with closing(sqlite3.connect(Path(temp) / "index.sqlite")) as db:
            db.execute("CREATE TABLE refs (kind TEXT, key TEXT, value TEXT, PRIMARY KEY(kind,key)) WITHOUT ROWID")
            frames, applications = check_telemetry(bundle, meta, scope, db)
            videos = check_media(bundle, meta, scope, frames, applications, db)
    return {**scope, "manifest_sha256": expected, "payload_bytes": meta["payload_bytes"], "files": len(meta["files"]),
            "source_kind": TEST, "statistics": meta["statistics"], "outcome_state": outcome,
            "telemetry": meta["telemetry"], "evidence": meta["evidence"], "verified_video_packet_frames": videos,
            "verification": "native_cpu_preview_only"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.source, args.expected_sha256, args.scratch), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
