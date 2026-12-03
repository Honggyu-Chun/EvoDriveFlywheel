"""Validate large Pilot streams with a disk-backed temporary reference index."""

from collections import Counter
from contextlib import closing
from fractions import Fraction
from itertools import zip_longest
import json
import sqlite3

from phase6_ingest import (
    STREAMS, check_frame_clock, integer, json_object, observation_index, prediction_index,
    recorded_frame, require, row_id, validate_controls, validate_coordinate_frames, validate_events,
)
from phase6_live import CONTROL_LIMIT, FILES


ROW_LIMIT = 1024 ** 2


class DiskMap:
    def __init__(self, connection, kind, fields=()):
        self.connection, self.kind, self.fields = connection, kind, fields

    def key(self, value):
        return (self.kind, json.dumps(value, separators=(",", ":")))

    def __contains__(self, value):
        return self.connection.execute("SELECT 1 FROM refs WHERE kind=? AND key=?", self.key(value)).fetchone() is not None

    def __setitem__(self, key, value):
        if self.fields:
            value = {field: value[field] for field in self.fields}
        self.connection.execute("INSERT OR REPLACE INTO refs VALUES (?, ?, ?)", (*self.key(key), json.dumps(value, allow_nan=False)))

    def __getitem__(self, key):
        row = self.connection.execute("SELECT value FROM refs WHERE kind=? AND key=?", self.key(key)).fetchone()
        if row is None:
            raise KeyError(key)
        return json.loads(row[0])

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def add(self, key):
        self[key] = True


def read_json(path):
    with path.open("rb") as source:
        data = source.read(CONTROL_LIMIT + 1)
    require(len(data) <= CONTROL_LIMIT, "oversized control JSON")
    return json_object(data)


def matching_scope(row, scope):
    return all(row.get(key) == value for key, value in scope.items())


def check_manifests(intake, bundle):
    run = read_json(bundle / FILES["run_manifest"])
    attempt = read_json(bundle / FILES["attempt_manifest"])
    source = intake.meta["source_kind"]
    require(run.get("run_id") == intake.meta["evaluation_batch_id"] and run.get("source_kind") == source,
            "original Run manifest does not match scope or provenance")
    require(matching_scope(attempt, intake.scope) and attempt.get("source_kind") == source
            and attempt.get("execution_state") == intake.meta["execution_state"], "original Attempt manifest does not match scope or provenance")
    if intake.meta["producer_commit"] is not None:
        require(run.get("producer_commit") == intake.meta["producer_commit"], "original Run producer commit differs from intake")
    official = None
    if FILES["official_evaluation"] in intake.files:
        raw = read_json(bundle / FILES["official_evaluation"])
        records = raw.get("_checkpoint", {}).get("records")
        require(isinstance(records, list) and len(records) <= 1 and all(isinstance(row, dict) for row in records),
                "official result is outside this Attempt scope")
        require(records or intake.meta["execution_state"] != "completed", "completed Attempt has no official record")
        if records:
            record = records[0]
            expected_id = attempt.get("official_record_route_id")
            require(isinstance(expected_id, str) and expected_id and record.get("route_id") == expected_id
                    and isinstance(record.get("status"), str) and record["status"], "official record does not match its Attempt route")
            official = {"route_record_id": expected_id, "status": record["status"]}
    if FILES["capture_manifest"] in intake.files:
        manifest = read_json(bundle / FILES["capture_manifest"])
        status = read_json(bundle / FILES["capture_status"])
        require(manifest.get("schema") == "phase6/v0.1" and manifest.get("data_role") == "evaluation_only"
                and manifest.get("source_kind") == source and matching_scope(manifest, intake.scope),
                "Producer capture manifest schema, scope or provenance mismatch")
        capture = intake.meta["capture_state"]
        require(manifest.get("capture_state") == status.get("state") == capture
                and (capture == "complete" or status.get("reason")), "capture state or partial reason mismatch")
        validate_coordinate_frames(manifest)
        commitments = manifest.get("files")
        expected_streams = {f"{stream}.jsonl" for stream in STREAMS if FILES[stream] in intake.files}
        require(isinstance(commitments, dict) and commitments.keys() & {f"{stream}.jsonl" for stream in STREAMS} == expected_streams,
                "Producer base stream inventory does not match intake")
        for name, item in commitments.items():
            declared = intake.files.get(f"capture/{name}")
            require(declared is not None and isinstance(item, dict)
                    and (item.get("sha256"), item.get("bytes")) == (declared["sha256"], declared["bytes"]),
                    "Producer file commitment disagrees with intake")
    return official


def rows(path, scope, *, expected_schema=None):
    with path.open("rb") as source:
        while data := source.readline(ROW_LIMIT + 1):
            require(len(data) <= ROW_LIMIT, f"overlong JSONL record: {path.name}")
            row = json_object(data)
            require(matching_scope(row, scope), f"cross Run, Attempt or route in {path.name}")
            if expected_schema is not None:
                require(row.get("schema") == expected_schema, f"unexpected Producer row schema in {path.name}")
            yield row


def check_window(row, frames):
    first, last = row.get("start_world_frame"), row.get("end_world_frame")
    if first is None and last is None:
        require(row.get("reason") and row.get("state") != "complete", "missing evidence window reason required")
    else:
        x = recorded_frame(frames, first)
        y = recorded_frame(frames, last)
        require(first <= last and (row.get("start_simulation_time_us"), row.get("end_simulation_time_us"))
                == (x["simulation_time_us"], y["simulation_time_us"]), "evidence clock does not match World Frame range")
    return first, last


def validate_candidates(rows_by_role, frames, predictions, official, connection, media):
    candidates, failures, evidence = (DiskMap(connection, name) for name in ("candidate", "failure", "evidence"))
    clips = {}
    for row in rows_by_role("candidates"):
        key = row_id(row.get("candidate_id"))
        require(key not in candidates, "duplicate Candidate ID")
        check_frame_clock(row, frames)
        pred = row.get("prediction_id")
        if pred is not None:
            require(row_id(pred) in predictions and predictions[pred]["world_frame"] <= row["world_frame"],
                    "Candidate Prediction not available on this frame")
        candidates[key] = row["world_frame"]
    for row in rows_by_role("failures"):
        key = row_id(row.get("failure_event_id"))
        require(key not in failures, "duplicate Failure ID")
        check_frame_clock(row, frames)
        candidate, event = row.get("candidate_id"), row.get("official_event_id")
        require((candidate is None or row_id(candidate) in candidates) and (event is None or row_id(event) in official)
                and (candidate or event or row.get("reference_missing_reason")), "Failure Candidate or official Event reference mismatch")
        failures[key] = row["world_frame"]
    for row in rows_by_role("evidence"):
        key = row_id(row.get("evidence_id"))
        require(key not in evidence and row_id(row.get("failure_event_id")) in failures,
                "Evidence Failure reference mismatch or duplicate")
        require(row.get("state") in ("complete", "partial", "missing"), "invalid Evidence state")
        require(row["state"] == "complete" or row.get("reason"), "partial Evidence reason required")
        window = check_window(row, frames)
        clip = row.get("media_id")
        if clip is not None:
            require(isinstance(clip, str) and clip in media and clip not in clips and None not in window,
                    "Evidence references wrong, duplicate or unbounded media")
            clips[clip] = window
        else:
            require(row.get("media_missing_reason"), "Evidence without media needs disposition")
        evidence.add(key)
    require(clips.keys() == media.keys(), "declared media is not referenced by Evidence")
    return clips


def verify_video(path, timeline, frames, window):
    import av

    count = 0
    last_pts, last_frame = -1, -1
    first_us, last_us = None, None
    with av.open(str(path)) as video:
        require(len(video.streams.video) == 1, "exactly one video stream required")
        expected_container = "mp4" if path.suffix == ".mp4" else "matroska"
        require(expected_container in video.format.name.split(","), "video container differs from declared role path")
        stream = video.streams.video[0]
        stream.codec_context.thread_count = 1
        for frame, row in zip_longest(video.decode(video=0), timeline):
            require(frame is not None and row is not None, "encoded video and PTS row counts differ")
            pts, world = row.get("pts"), row.get("world_frame")
            require(integer(pts) and pts > last_pts and integer(world) and world > last_frame
                    and window[0] <= world <= window[1] and isinstance(row.get("pts_time_base"), str), "invalid PTS window ordering")
            base = Fraction(row["pts_time_base"])
            require(base > 0 and frame.pts == pts and frame.time_base == base, "PTS differs from actual encoded presentation")
            origin = recorded_frame(frames, world)
            require(row.get("simulation_time_us") == origin["simulation_time_us"]
                    and row.get("route_time_us") == origin["route_time_us"]
                    and "observation_id" in row and row["observation_id"] == origin["observation_id"], "PTS World Frame and observation identity mismatch")
            micros = int(pts * base * 1_000_000)
            first_us = micros if first_us is None else first_us
            last_us, last_pts, last_frame = micros, pts, world
            count += 1
        require(count > 0, "empty video or PTS timeline")
        duration = int(stream.duration * stream.time_base * 1_000_000) if stream.duration is not None else None
    return {"encoded_frames_verified": count, "first_pts_us": first_us, "last_pts_us": last_us, "stream_duration_us": duration}


def validate_snapshot(intake, bundle, index_path):
    official_status = check_manifests(intake, bundle)
    counts = Counter()

    def rows_by_role(role):
        relative = FILES[role]
        if relative in intake.files:
            for row in rows(bundle / relative, intake.scope, expected_schema="phase6/v0.1"):
                counts[role] += 1
                yield row

    with closing(sqlite3.connect(index_path)) as db:
        db.execute("CREATE TABLE refs (kind TEXT, key TEXT, value TEXT, PRIMARY KEY(kind,key)) WITHOUT ROWID")
        db.execute("PRAGMA cache_size=-8192")
        frames = DiskMap(db, "frame", ("world_frame", "observation_id", "simulation_time_us", "route_time_us"))
        observations = DiskMap(db, "observation", ("world_frame",))
        predictions = DiskMap(db, "prediction", ("world_frame", "generated_simulation_time_us"))
        events = DiskMap(db, "official", ("first_seen_world_frame", "revision"))
        generated = DiskMap(db, "generated", ("world_frame", "reference", "generated_simulation_time_us",
                                               "generated_route_time_us", "generated_monotonic_time_ns"))
        observation_index(rows_by_role("observations"), frames=frames, observations=observations)
        require(counts["observations"] or intake.meta["capture_state"] != "complete", "complete capture contains no world observations")
        prediction_index(rows_by_role("predictions"), frames, observations, predictions=predictions)
        validate_controls(rows_by_role("controls"), frames, predictions, generated=generated, applications=DiskMap(db, "applied"))
        validate_events(rows_by_role("exposures"), rows_by_role("official_events"), frames,
                        seen_exposures=DiskMap(db, "exposure"), events=events)
        clips = validate_candidates(rows_by_role, frames, predictions, events, db, intake.media)
        media = {}
        for clip, files in intake.media.items():
            media[clip] = {**files, **verify_video(bundle / files["video"], rows(bundle / files["video_pts"], intake.scope), frames, clips[clip])}
    return {"official": official_status, "records": {role: counts[role] for role, relative in FILES.items() if
                                                      relative.endswith(".jsonl") and relative in intake.files},
            "media": {"status": "AVAILABLE", "clips": media} if media else
                     {"status": "NOT_AVAILABLE", **intake.meta["missing_roles"]["media"]}}
