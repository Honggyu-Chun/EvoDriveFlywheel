"""Derived, bounded lookup of verified native SIM rows and presentation times."""

from contextlib import contextmanager, closing
import json
import sqlite3

from phase6_ingest import integer, require
from phase6_sim_export_check import EVIDENCE, STREAM_PATHS, rows
from phase6_trigger_lifecycle import INCONSISTENT, JOURNAL_LIMIT_MIB, SIGNALS, invalid_risk_lifecycles, trusted_signal

INDEX = "replay.sqlite"
PAGE_LIMIT = 100
FRAME_LIMIT = 256
RESPONSE_LIMIT = 8 * 1024**2
TIERS = "phase6-tiers/"
CALIBRATION = TIERS + "calibration.json"
ROUTE_VIDEO = TIERS + "route.mkv"
CAMERA_JOURNAL = TIERS + "camera-clips.jsonl"


def compact(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def index_capture(bundle, files, index):
    def stream(name):
        return rows(bundle / name) if name in files else iter(())

    with closing(sqlite3.connect(index)) as db, db:
        db.executescript("""
            CREATE TABLE frames (kind TEXT, frame INTEGER, ref TEXT, row TEXT);
            CREATE INDEX frame_lookup ON frames (kind, frame);
            CREATE UNIQUE INDEX prediction_lookup ON frames (ref) WHERE kind = 'predictions';
            CREATE TABLE events (event TEXT, kind TEXT, frame INTEGER, row TEXT);
            CREATE INDEX event_lookup ON events (event, kind);
            CREATE TABLE videos (video TEXT PRIMARY KEY, event TEXT, artifact TEXT, row TEXT);
            CREATE INDEX video_event ON videos (event);
            CREATE TABLE timeline (video TEXT, pts INTEGER, row TEXT, PRIMARY KEY (video, pts)) WITHOUT ROWID;
            CREATE TABLE camera_clips (clip TEXT PRIMARY KEY, event TEXT, row TEXT);
            CREATE INDEX camera_event ON camera_clips (event);
            CREATE TABLE packs (clip TEXT, frame INTEGER, row TEXT, PRIMARY KEY (clip, frame)) WITHOUT ROWID;
        """)
        for stream_name in ("observations", "predictions", "controls"):
            for row in stream(STREAM_PATHS[stream_name]):
                db.execute("INSERT INTO frames VALUES (?, ?, ?, ?)",
                           (stream_name, row["world_frame"], row.get("prediction_id"), compact(row)))
        for name, kind in ((STREAM_PATHS["official_events"], "official"), (SIGNALS, "signal")):
            for row in stream(name):
                # Preserve declared occurrence and first-observed clocks in the original row.
                frame = row.get("world_frame") if kind == "official" else row.get("source", {}).get("world_frame")
                db.execute("INSERT INTO events VALUES (?, ?, ?, ?)", (row["event_id"], kind, frame, compact(row)))
        for clip in stream(EVIDENCE + "clips.jsonl"):
            if clip.get("video") is not None:
                video = clip["clip_id"]
                path = EVIDENCE + clip["video"]["path"]
                details = {k: value for k, value in clip.items() if k != "pts"}
                add_video(db, video, clip["event_id"], path, details, iter(clip["pts"]))
        reference = EVIDENCE + "reference.mkv"
        if reference in files:
            details = json.loads((bundle / (EVIDENCE + "reference.json")).read_bytes())
            add_video(db, "reference", None, reference, details, stream(EVIDENCE + "reference-pts.jsonl"))
        if ROUTE_VIDEO in files:
            status = json.loads((bundle / (TIERS + "status.json")).read_bytes())
            add_video(db, "route_overview", None, ROUTE_VIDEO, status["route_video"], stream(TIERS + "route-pts.jsonl"))
        for clip in stream(CAMERA_JOURNAL):
            clip_id, event_id = clip["clip_id"], clip["event_id"]
            details = {key: value for key, value in clip.items() if key != "frames"}
            db.execute("INSERT INTO camera_clips VALUES (?, ?, ?)", (clip_id, event_id, compact(details)))
            db.executemany("INSERT INTO packs VALUES (?, ?, ?)",
                           ((clip_id, frame["world_frame"], compact(frame)) for frame in clip["frames"]))


def video_role(artifact):
    if artifact == ROUTE_VIDEO:
        return "route_overview_video"
    if artifact == EVIDENCE + "reference.mkv":
        return "full_reference_video"
    return "event_clip_video"


def add_video(db, video, event, artifact, details, timeline):
    db.execute("INSERT INTO videos VALUES (?, ?, ?, ?)", (video, event, artifact, compact(details)))
    db.executemany("INSERT INTO timeline VALUES (?, ?, ?)", ((video, row["pts"], compact(row)) for row in timeline))


@contextmanager
def readable_index(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        yield db


def decoded(query):
    result, size = [], 0
    for (value,) in query:
        size += len(value.encode())
        if size > RESPONSE_LIMIT:
            raise OverflowError("native replay page exceeds the response byte budget")
        result.append(json.loads(value))
    return result


def read_frame(db, world_frame):
    def by_kind(kind):
        matches = decoded(db.execute("SELECT row FROM frames WHERE kind=? AND frame=? ORDER BY rowid LIMIT ?",
                                     (kind, world_frame, FRAME_LIMIT + 1)))
        if len(matches) > FRAME_LIMIT:
            raise OverflowError("too many native rows for a single Frame")
        return matches

    observation = by_kind("observations")
    if not observation:
        return None
    controls = by_kind("controls")
    used = dict.fromkeys(row.get("prediction_id") for row in controls if row["record_kind"] == "applied")
    applied = []
    for prediction in used.keys() - {None}:
        applied.extend(decoded(db.execute("SELECT row FROM frames WHERE kind='predictions' AND ref=?", (prediction,))))
    applied.sort(key=lambda row: (row["world_frame"], row["prediction_id"]))
    return bounded({"observation": observation[0], "controls": controls, "predictions": by_kind("predictions"),
                    "applied_prediction_references": applied})


def bounded(value):
    if len(compact(value).encode()) > RESPONSE_LIMIT:
        raise OverflowError("native replay page exceeds the response byte budget")
    return value


def page_size(offset, limit):
    require(integer(offset) and offset <= 2**31 - 1 and integer(limit) and 1 <= limit <= PAGE_LIMIT, "invalid native page range")


def event_exists(db, event_id):
    return db.execute("SELECT 1 FROM events WHERE event=? LIMIT 1", (event_id,)).fetchone() is not None


def read_events(db, offset, limit):
    page_size(offset, limit)
    groups = db.execute("""
        SELECT event, COUNT(*), MIN(frame) FROM events GROUP BY event
        ORDER BY MIN(frame) IS NULL, MIN(frame), event LIMIT ? OFFSET ?
        """, (limit, offset))
    items = [read_event(db, event, records, first_frame) for event, records, first_frame in groups]
    total = db.execute("SELECT COUNT(DISTINCT event) FROM events").fetchone()[0]
    return bounded({"events": items, "total": total, "offset": offset, "limit": limit})


def indexed_signals(db, event):
    size = 0
    for number, value in db.execute("SELECT rowid,row FROM events WHERE event=? AND kind='signal' ORDER BY rowid", (event,)):
        # The SQLite projection uses the producer's compact JSON encoding, without the JSONL newline.
        size += len(value.encode()) + 1
        if size > JOURNAL_LIMIT_MIB * 1024**2:
            raise OverflowError("native signals exceed the evidence journal byte budget")
        yield number, json.loads(value)


def recorded_signals(db, event):
    result = [row for _, row in indexed_signals(db, event)]
    invalid = invalid_risk_lifecycles(result)
    return [row for row in result if trusted_signal(row, invalid)], invalid


def media_signal_matches(db, metadata):
    signal = metadata.get("signal") or {}
    if signal.get("level") != "B":
        return True
    accepted, _ = recorded_signals(db, metadata["event_id"])
    return signal.get("phase") == "detected" and signal.get("actor_id") == metadata.get("actor_id") and signal in accepted


def read_event(db, event, records=None, first_frame=None):
    if records is None:
        records, first_frame = db.execute("SELECT COUNT(*), MIN(frame) FROM events WHERE event=?", (event,)).fetchone()
    if not records:
        return None
    last = db.execute("SELECT row FROM events WHERE event=? AND kind='official' ORDER BY rowid DESC LIMIT 1", (event,)).fetchone()
    signals, invalid = recorded_signals(db, event)
    first_signal = min((row for row in signals if integer((row.get("source") or {}).get("world_frame"))),
                       key=lambda row: row["source"]["world_frame"], default=None)
    videos = db.execute("SELECT video,row FROM videos WHERE event=?", (event,))
    video = next((key for key, raw in videos if media_signal_matches(db, json.loads(raw))), None)
    if invalid:
        official_first = db.execute("SELECT MIN(frame) FROM events WHERE event=? AND kind='official'", (event,)).fetchone()[0]
        clocks = (official_first, first_signal["source"]["world_frame"] if first_signal else None)
        first_frame = min((value for value in clocks if value is not None), default=None)
    return {"event_id": event, "first_indexed_world_frame": first_frame, "records": records,
            "official": json.loads(last[0]) if last else None, "signal": signals[-1] if signals else None,
            "first_signal": first_signal, "video_id": video,
            **({"risk_lifecycle_missing_reason": INCONSISTENT} if invalid else {})}


def read_videos(db, offset, limit):
    page_size(offset, limit)
    rows = db.execute("SELECT video, event, artifact, row FROM videos ORDER BY video")
    videos, total = [], 0
    for video, event, artifact, row in rows:
        metadata = json.loads(row)
        if media_signal_matches(db, metadata):
            if offset <= total < offset + limit:
                videos.append({"video_id": video, "event_id": event, "artifact": artifact, "role": video_role(artifact), "metadata": metadata})
            total += 1
    return bounded({"videos": videos, "total": total, "offset": offset, "limit": limit})


def read_timeline(db, video, offset=0, limit=PAGE_LIMIT, pts=None):
    item = db.execute("SELECT artifact, row FROM videos WHERE video=?", (video,)).fetchone()
    if item is None:
        return None
    artifact, video_row = item
    metadata = json.loads(video_row)
    if not media_signal_matches(db, metadata):
        return None
    result = {"video_id": video, "artifact": artifact, "role": video_role(artifact), "metadata": metadata}
    if pts is not None:
        require(integer(pts) and pts <= 2**63 - 1, "invalid native PTS")
        row = db.execute("SELECT row FROM timeline WHERE video=? AND pts=?", (video, pts)).fetchone()
        return bounded({**result, "frame": json.loads(row[0])}) if row else None
    page_size(offset, limit)
    result["frames"] = decoded(db.execute("SELECT row FROM timeline WHERE video=? ORDER BY pts LIMIT ? OFFSET ?", (video, limit, offset)))
    result["total"] = db.execute("SELECT COUNT(*) FROM timeline WHERE video=?", (video,)).fetchone()[0]
    return bounded({**result, "offset": offset, "limit": limit})



def read_camera_clips(db, offset, limit, event=None):
    page_size(offset, limit)
    where, filter_args = ("WHERE event=?", (event,)) if event is not None else ("", ())
    rows = db.execute(f"SELECT row FROM camera_clips {where} ORDER BY clip", filter_args)
    clips, total = [], 0
    for raw, in rows:
        clip = json.loads(raw)
        if media_signal_matches(db, clip):
            if offset <= total < offset + limit:
                clips.append(clip)
            total += 1
    for clip in clips:
        clip["packs"] = [{"world_frame": frame, "bytes": row["bytes"], "sha256": row["sha256"]}
                         for frame, raw in db.execute("SELECT frame, row FROM packs WHERE clip=? ORDER BY frame", (clip["clip_id"],))
                         for row in [json.loads(raw)]]
    return bounded({"camera_clips": clips, "total": total, "offset": offset, "limit": limit})


def read_camera_pack(db, clip, frame):
    row = db.execute("SELECT packs.row, camera_clips.row FROM packs JOIN camera_clips USING (clip) WHERE clip=? AND frame=?",
                     (clip, frame)).fetchone()
    return json.loads(row[0]) if row and media_signal_matches(db, json.loads(row[1])) else None
