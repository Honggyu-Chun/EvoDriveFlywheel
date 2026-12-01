"""Small, explicitly synthetic media and diagnosis extension for DATA replay."""

from fractions import Fraction
from io import BytesIO


MEDIA_FILES = {"fixture.mp4", "video_timeline.json", "automatic_diagnosis.json"}
FIXTURE_KIND = "synthetic_review_fixture"


def video_timing(video):
    import av

    with av.open(BytesIO(video)) as container:
        if len(container.streams.video) != 1:
            raise ValueError("Expected one fixture video stream")
        frames = list(container.decode(video=0))
    if not frames:
        raise ValueError("Fixture video decoded no frames")
    time_base = frames[0].time_base
    if not time_base or any(frame.pts is None or frame.time_base != time_base for frame in frames):
        raise ValueError("Fixture video has no consistent decoded presentation clock")
    return [time_base.numerator, time_base.denominator], [frame.pts for frame in frames]


def evidence_for(manifest, records, payloads, parse, require):
    if manifest.get("evidence_kind") != FIXTURE_KIND:
        return None
    timeline = parse(payloads["video_timeline.json"])
    diagnoses = parse(payloads["automatic_diagnosis.json"])
    scope = {key: manifest[key] for key in ("evaluation_run_id", "attempt_id")}
    for item in (timeline, diagnoses):
        require(all(item.get(key) == value for key, value in scope.items()), "evidence crosses evaluation identity")
    time_base = timeline.get("time_base")
    require(isinstance(time_base, list) and len(time_base) == 2
            and all(type(n) is int and n > 0 for n in time_base), "invalid fixture time base")
    require(timeline.get("video_sha256") == manifest["files"]["fixture.mp4"]["sha256"], "timeline video hash mismatch")
    stamp_unit = Fraction(*time_base) * 1_000_000
    frames = {row["world_frame"]: row for row in records["observations"]}
    video_frames = timeline.get("frames")
    require(isinstance(video_frames, list) and video_frames, "video frame mapping is empty")
    last_pts, last_frame, first_time = -1, -1, None
    for item in video_frames:
        require(isinstance(item, dict), "invalid PTS mapping record")
        frame, pts = item.get("world_frame"), item.get("pts")
        require(type(frame) is int and frame in frames and frame > last_frame
                and type(pts) is int and pts > last_pts, "invalid PTS or original World Frame mapping")
        original = frames[frame]
        origin = original["simulation_time_us"]
        if first_time is None:
            first_time = origin
        require(item.get("simulation_time_us") == origin
                and item.get("observation_id") == original["observation_id"]
                and item.get("pts_us") == round(pts * stamp_unit)
                and item["pts_us"] == origin - first_time, "PTS disagrees with original observation identity or clock")
        last_pts, last_frame = pts, frame
    events = {(row["event_id"], row["revision"]): row for row in records["official_events"]}
    diagnostic_rows = diagnoses.get("events")
    require(isinstance(diagnostic_rows, list), "missing automatic diagnoses")
    seen = set()
    for row in diagnostic_rows:
        require(isinstance(row, dict) and isinstance(row.get("event_id"), str)
                and type(row.get("event_revision")) is int, "invalid diagnostic event record")
        key = (row.get("event_id"), row.get("event_revision"))
        require(key in events and key not in seen, "diagnosis crosses event identity")
        seen.add(key)
        allowed = row.get("evidence_world_frames")
        require(isinstance(allowed, list) and all(type(n) is int and n in frames for n in allowed)
                and allowed == sorted(set(allowed)), "diagnostic evidence has invalid World Frames")
        require(all(isinstance(row.get(key), str) and row[key] for key in ("rule_id", "rule_version"))
                and row.get("evidence_state") in ("available", "partial", "insufficient"), "diagnostic provenance missing")
        diagnosis = row["automatic_diagnosis"]
        require(isinstance(diagnosis, dict) and isinstance(diagnosis.get("candidate_causes"), list)
                and all(isinstance(cause, str) for cause in diagnosis["candidate_causes"]), "invalid automatic cause candidates")
    return {"timeline": timeline, "diagnoses": diagnostic_rows}


def verify_encoded_timing(bundle):
    if bundle.evidence is None:
        return
    expected = bundle.evidence["timeline"]
    base, points = video_timing(bundle.payloads["fixture.mp4"])
    if base != expected["time_base"] or points != [frame["pts"] for frame in expected["frames"]]:
        raise ValueError("Decoded fixture PTS do not match the declared mapping")
