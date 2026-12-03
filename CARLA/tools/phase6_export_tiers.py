"""Admit route overview and six-camera clips as separate verified artifact roles."""

import hashlib
from io import BytesIO
import struct
from zipfile import ZIP_STORED, ZipFile

from phase6_export_media import (
    SIGNALS,
    media_facts,
    optional_rows,
    path_for,
    record_order,
)
from phase6_export_validation import (
    IDENTITY,
    clock,
    digest,
    integer,
    require,
    rows,
    vector,
    video_packets,
)


ROOT = "phase6-tiers"
STATUS = f"{ROOT}/status.json"
CALIBRATION = f"{ROOT}/calibration.json"
GAPS = f"{ROOT}/gaps.jsonl"
FRAMES = f"{ROOT}/route-frames.jsonl"
PTS = f"{ROOT}/route-pts.jsonl"
VIDEO = f"{ROOT}/route.mkv"
CLIPS = f"{ROOT}/camera-clips.jsonl"
CAMERAS = ("rgb_1", "rgb_2", "rgb_3", "rgb_6", "rgb_5", "rgb_4")

OBJECTS = {STATUS: "video_tiers_status", CALIBRATION: "camera_calibration"}
JOURNALS = {
    GAPS: "video_tiers_gap_journal",
    FRAMES: "route_overview_source_index",
    PTS: "route_overview_pts_index",
    CLIPS: "six_camera_event_index",
}
MEDIAS = (
    (rf"{ROOT}/route\.mkv", "route_overview_video"),
    (rf"{ROOT}/route-jpeg/[0-9]+\.jpg", "route_overview_jpeg"),
    (rf"{ROOT}/camera-packs/[a-f0-9]{{64}}-[0-9]+\.frame", "six_camera_event_pack"),
)
CAPS = {
    "video_tiers_journal": 16 * 1024**2,
    "route_overview_jpeg": 48 * 1024**2,
    "route_overview_video": 48 * 1024**2,
    "six_camera_event_pack": 256 * 1024**2,
}
PER_FILE = {"route_overview_jpeg": 48 * 1024, "six_camera_event_pack": 2 * 1024**2}


def video_declared(status):
    route = status.get("route_video", {})
    return bool(
        route.get("video") and "route_pts_index_partial" not in route.get("reasons", [])
    )


def tier_sources(attempt, read_json):
    sources = {
        name: attempt / name
        for name in (*OBJECTS, *JOURNALS)
        if name != PTS and ((attempt / name).exists() or (attempt / name).is_symlink())
    }
    for row in optional_rows(attempt, FRAMES, sources):
        name = path_for(row["path"], r"[0-9]+\.jpg", f"{ROOT}/route-jpeg")
        sources[name] = attempt / name
    for clip in optional_rows(attempt, CLIPS, sources):
        for row in clip["frames"]:
            name = path_for(
                row["path"], r"[a-f0-9]{64}-[0-9]+\.frame", f"{ROOT}/camera-packs"
            )
            sources[name] = attempt / name
    if STATUS in sources and video_declared(read_json(sources[STATUS])[0]):
        sources.update({VIDEO: attempt / VIDEO, PTS: attempt / PTS})
    return sources


def camera_refs(refs, row):
    frame = refs.frame(row)
    observed = refs.frames[frame]
    capture = row.get("capture")
    require(
        isinstance(capture, dict)
        and observed["obs"] is not None
        and capture.get("observation_id") == observed["obs"]
        and capture.get("synthetic_frame") is False
        and capture.get("repeated_frame") is False,
        "tier observation identity or source frame disposition differs",
    )
    cameras = capture.get("cameras")
    require(
        isinstance(cameras, dict) and set(cameras) == set(CAMERAS),
        "tier camera inventory differs",
    )
    for tag, native in cameras.items():
        require(isinstance(native, dict), "invalid camera evidence")
        pair = native.get("sensor_frame"), native.get("sensor_time_us")
        if native.get("state") == "observed":
            require(
                integer(pair[1])
                and pair[0] == frame
                and abs(pair[1] - clock(row)[0]) <= 1
                and pair == observed["cameras"].get(tag)
                and native.get("source"),
                f"camera frame/time or source mismatch: {tag}",
            )
        else:
            require(
                native.get("state") == "missing"
                and native.get("reason")
                and pair == observed["cameras"].get(tag, (None, None)),
                "missing camera lacks disposition or has mismatched native frame",
            )
    return frame, capture


def check_overview(bundle, files, refs, status, checked):
    raw = {}
    previous = (-1, -1, -1)
    for row in optional_rows(bundle, FRAMES, files):
        frame, capture = camera_refs(refs, row)
        require(
            row.get("path") == f"{frame}.jpg" and len(raw) < 1024,
            "overview source path or frame cap",
        )
        missing = [
            tag for tag in CAMERAS if capture["cameras"][tag]["state"] != "observed"
        ]
        require(
            missing != list(CAMERAS) and capture.get("missing_tiles") == missing,
            "overview tile sources differ from coverage declaration",
        )
        gap = None if not raw else row["simulation_time_us"] - previous[1]
        require(
            gap == capture.get("gap_from_previous_simulation_us"),
            "overview missing gap differs from source clocks",
        )
        previous = record_order(previous, row)
        media_facts(files, f"{ROOT}/route-jpeg/{frame}.jpg", row, checked)
        raw[frame] = row
    item = status.get("route_video", {})
    if not status or status.get("state") == "incomplete":
        require(
            VIDEO not in files and PTS not in files,
            "overview video needs finalized status",
        )
        return {
            "state": "partial" if raw else "missing_error",
            "reason": "tier_status_unfinalized" if status else "tier_status_missing",
            "frames": len(raw),
        }
    require(
        integer(item.get("world_frames_due"))
        and item["world_frames_due"] >= len(raw)
        and item.get("frame_count") == len(raw)
        and item.get("state") in ("complete", "partial", "missing_error")
        and isinstance(item.get("reasons"), list),
        "overview capture status differs from frame index",
    )
    bounds = [next(iter(raw)), next(reversed(raw))] if raw else None
    require(
        item.get("actual_bounds_world_frame") == bounds
        and item.get("actual_bounds_simulation_time_us")
        == ([raw[frame]["simulation_time_us"] for frame in bounds] if bounds else None),
        "overview actual bounds differ from observed records",
    )
    if item["state"] == "complete":
        require(
            len(raw) == item["world_frames_due"]
            and not item["reasons"]
            and raw
            and all(not row["capture"]["missing_tiles"] for row in raw.values()),
            "overview complete despite missing coverage",
        )
    if video_declared(status):
        spec = item["video"]
        require(
            PTS in files
            and spec.get("path") == "route.mkv"
            and spec.get("nominal_hz") == 4
            and (spec.get("width"), spec.get("height")) == (384, 256),
            "overview MKV/PTS declaration mismatch",
        )
        media_facts(files, VIDEO, spec, checked)

        def mapping():
            for source, row in zip(raw.values(), rows(bundle / PTS), strict=True):
                require(
                    all(row.get(k) == val for k, val in source.items()),
                    "overview PTS refers to a different source",
                )
                yield row

        video_packets(bundle / VIDEO, mapping(), spec)
    else:
        require(
            VIDEO not in files and PTS not in files and item["state"] != "complete",
            "unverified overview MKV/PTS",
        )
    return {
        "state": item["state"],
        "reasons": item["reasons"],
        "frames": len(raw),
        "video": VIDEO if VIDEO in files else None,
        "pts": PTS if PTS in files else None,
    }


def check_calibration(bundle, files, identity, status, read_json):
    recorded = status.get("six_camera_evidence", {}).get("calibration")
    if CALIBRATION not in files:
        require(
            recorded is None
            or (recorded.get("state") == "missing" and recorded.get("reason")),
            "declared native calibration bytes absent",
        )
        return None
    data = read_json(bundle / CALIBRATION)[0]
    if recorded is None and (not status or status.get("state") == "incomplete"):
        recorded = {
            "path": "calibration.json",
            "state": data.get("state"),
            **{k: files[CALIBRATION][k] for k in ("bytes", "sha256")},
        }
    require(
        all(data.get(k) == identity[k] for k in IDENTITY)
        and isinstance(recorded, dict)
        and recorded.get("path") == "calibration.json"
        and all(recorded.get(k) == files[CALIBRATION][k] for k in ("bytes", "sha256"))
        and data.get("state") == recorded.get("state")
        and data.get("source")
        and data.get("transform_convention")
        and data.get("mount_axes") == ["forward", "right", "up"],
        "calibration provenance or file digest differs",
    )
    cameras, order = data.get("cameras"), data.get("model_stitch_order")
    require(
        isinstance(cameras, dict)
        and set(cameras) == set(CAMERAS)
        and isinstance(order, list)
        and bool(order)
        and len(set(order)) == len(order)
        and set(order) <= set(CAMERAS),
        "calibrated camera mapping differs from rig",
    )
    for camera in cameras.values():
        if camera.get("state") == "available":
            matrix = camera.get("camera_to_imu_4x4")
            require(
                (camera.get("width"), camera.get("height")) == (384, 384)
                and isinstance(matrix, list)
                and len(matrix) == 4
                and all(vector(row, 4) for row in matrix)
                and vector(camera.get("intrinsics_fx_fy_cx_cy"), 4)
                and min(camera["intrinsics_fx_fy_cx_cy"][:2]) > 0
                and camera.get("camera_id")
                and vector(camera.get("carla_ego_mount_xyz_m"), 3)
                and vector(camera.get("carla_ego_mount_roll_pitch_yaw_deg"), 3),
                "invalid native calibration",
            )
        else:
            require(
                camera.get("state") == "missing" and camera.get("reason"),
                "calibration absence unexplained",
            )
    return recorded


def check_rgb(raw, spec):
    import cv2
    import numpy as np

    require(
        len(raw) < 1024**2 + 1
        and len(raw) > 24
        and raw[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
        "invalid lossless model RGB PNG",
    )
    width, height = struct.unpack(">II", raw[16:24])
    require(
        0 < width <= 2304
        and 0 < height <= 384
        and spec.get("shape") == [1, 3, height, width]
        and spec.get("numpy_dtype") in ("<f4", "=f4"),
        "unsupported exact model RGB geometry/dtype",
    )
    decoded = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    require(
        decoded is not None
        and decoded.shape == (height, width, 3)
        and decoded.dtype == np.uint8,
        "invalid model RGB payload",
    )
    array = np.ascontiguousarray(decoded.transpose(2, 0, 1)[None].astype(np.float32))
    require(
        int(array.nbytes) == spec.get("bytes")
        and hashlib.sha256(array).hexdigest() == spec.get("sha256"),
        "exact retained RGB differs from actual model input hash",
    )


def check_pack(path, refs, frame, capture, calibration):
    from PIL import Image

    refs.applied_capture(frame, capture)
    pred = capture.get("generated_prediction_id")
    require(
        pred is None or refs.predictions.get(pred) == frame,
        "detail generated prediction is not from this frame",
    )
    model, context = capture.get("model_input"), capture.get("world_context")
    require(
        isinstance(model, dict) and isinstance(context, dict),
        "missing model or context disposition",
    )
    if context.get("state") == "observed":
        actors = context.get("actors")
        require(
            context.get("coordinate_frame") == "carla_world"
            and context.get("source")
            and isinstance(actors, list)
            and len(actors) <= 24
            and all(
                integer(a.get("actor_id"))
                and vector(a.get("origin_world_m"), 3)
                and (a.get("type_id") or a.get("type_missing_reason"))
                for a in actors
            ),
            "invalid native actor evidence",
        )
    else:
        require(
            context.get("state") == "missing" and context.get("reason"),
            "world evidence missing reason",
        )
    if calibration is not None:
        require(
            capture.get("calibration") == calibration,
            "detail camera calibration reference differs",
        )
    else:
        require(
            capture.get("calibration", {}).get("state") == "missing"
            and capture["calibration"].get("reason"),
            "detail calibration absence unexplained",
        )
    aux = capture.get("auxiliary")
    names = {
        "semantic",
        "depth",
        "bounding_box",
        "bev_semantic",
        "radar_features",
        "radar_predictions",
    }
    require(
        isinstance(aux, dict)
        and (
            (aux.get("state") == "missing" and aux.get("reason"))
            or (
                set(aux) == names
                and all(
                    item.get("state")
                    in ("configured_off", "not_returned", "present_metadata_only")
                    and item.get("reason")
                    for item in aux.values()
                )
            )
        ),
        "auxiliary output disposition is incomplete",
    )

    members = {}
    missing = []
    for tag in CAMERAS:
        observed = capture["cameras"][tag]
        detail = observed.get("detail", {})
        if detail.get("path") is None:
            missing.append(tag)
            require(
                observed.get("reason") or detail.get("reason"),
                "detail camera absence unexplained",
            )
            continue
        require(
            observed.get("state") == "observed"
            and detail["path"] == f"{tag}.jpg"
            and observed.get("raw_bgra_bytes") == 384 * 384 * 4
            and digest(observed.get("raw_bgra_sha256")),
            "invalid native camera payload reference",
        )
        members[detail["path"]] = (detail.get("bytes"), detail.get("sha256"))
    require(
        missing == capture.get("missing_cameras") and members,
        "detailed camera coverage differs",
    )
    rgb = {}
    if model.get("state") == "observed":
        require(
            model.get("source") and isinstance(model.get("fields"), dict),
            "missing actual forward batch provenance",
        )
        for entry in model["fields"].values():
            if entry.get("state") == "exact_inline":
                raw = bytes.fromhex(entry.get("hex", ""))
                require(
                    len(raw) <= 512
                    and len(raw) == entry.get("bytes")
                    and hashlib.sha256(raw).hexdigest() == entry.get("sha256"),
                    "model scalar input SHA mismatch",
                )
        rgb = model["fields"].get("rgb", {})
        if rgb.get("state") == "exact_pack":
            require(rgb.get("path") == "model-rgb.png", "invalid exact model RGB path")
            members["model-rgb.png"] = (
                rgb.get("payload_bytes"),
                rgb.get("payload_sha256"),
            )
        elif rgb.get("state") == "digest_only":
            require(
                digest(rgb.get("sha256")) and rgb.get("reason"),
                "model RGB digest-only disposition missing",
            )
    else:
        require(
            model.get("state") == "missing" and model.get("reason"),
            "model input absence unexplained",
        )
    with ZipFile(path) as archive:
        infos = archive.infolist()
        require(
            len(infos) == len(members)
            and {entry.filename for entry in infos} == set(members),
            "camera pack inventory differs",
        )
        for entry in infos:
            name = entry.filename
            size, sha = members[name]
            require(
                integer(size)
                and entry.file_size == entry.compress_size == size
                and size <= (1024**2 if name.endswith(".png") else 160 * 1024)
                and entry.compress_type == ZIP_STORED,
                "camera pack member size or encoding differs",
            )
            raw = archive.read(entry)
            require(
                hashlib.sha256(raw).hexdigest() == digest(sha),
                "camera pack member SHA differs",
            )
            if name.endswith(".png"):
                check_rgb(raw, rgb)
            else:
                with Image.open(BytesIO(raw)) as photo:
                    require(
                        photo.format == "JPEG" and photo.size == (384, 384),
                        "camera pack image differs from native geometry",
                    )


def check_camera_clips(bundle, files, identity, refs, status, checked, read_json):
    calibration = check_calibration(bundle, files, identity, status, read_json)
    signals = {
        row["event_id"]: row
        for row in optional_rows(bundle, SIGNALS, files)
        if row.get("phase") == "detected"
    }
    seen = set()
    partial = 0
    for clip in optional_rows(bundle, CLIPS, files):
        event, clip_id = clip.get("event_id"), clip.get("clip_id")
        signal = signals.get(event)
        require(
            signal is not None
            and clip_id == hashlib.sha256(event.encode()).hexdigest()
            and clip_id not in seen
            and signal == clip.get("signal")
            and signal.get("actor_id") == clip.get("actor_id"),
            "six-camera clip lacks matching official or risk trigger",
        )
        seen.add(clip_id)
        limits = (
            signal["route_time_us"] - 10_000_000,
            signal["route_time_us"] + 5_000_000,
        )
        require(
            limits
            == (
                clip.get("requested_start_route_time_us"),
                clip.get("requested_end_route_time_us_exclusive"),
            ),
            "native evidence window differs from policy",
        )
        frames = clip.get("frames")
        require(
            isinstance(frames, list)
            and len(frames) <= 61
            and isinstance(clip.get("partial_reasons"), list)
            and clip.get("state")
            == ("partial" if clip["partial_reasons"] else "complete"),
            "invalid evidence clip state or window length",
        )
        observed = (
            [frames[0]["route_time_us"], frames[-1]["route_time_us"]]
            if frames
            else [None, None]
        )
        require(
            observed
            == [
                clip.get("actual_first_route_time_us"),
                clip.get("actual_last_route_time_us"),
            ],
            "six-camera actual coverage differs",
        )
        partial += int(clip["state"] == "partial")
        previous = (-1, -1, -1)
        for row in frames:
            frame, capture = camera_refs(refs, row)
            previous = record_order(previous, row)
            require(
                limits[0] <= row["route_time_us"] < limits[1]
                and row.get("path") == f"{clip_id}-{frame}.frame",
                "six-camera frame outside source event window",
            )
            name = f"{ROOT}/camera-packs/{row['path']}"
            media_facts(files, name, row, checked)
            check_pack(bundle / name, refs, frame, capture, calibration)
    item = status.get("six_camera_evidence", {})
    if status and status.get("state") != "incomplete":
        require(
            item.get("state") in ("complete", "partial")
            and isinstance(item.get("reasons"), list)
            and (item.get("events"), item.get("partial_events"))
            == (len(seen), partial),
            "event evidence totals differ from indexed clips",
        )
        if item.get("state") == "complete":
            require(
                not item["reasons"] and len(signals) == len(seen) and partial == 0,
                "complete cameras omit detected events",
            )
    unfinalized = status.get("state") == "incomplete"
    return {
        "state": ("partial" if seen or calibration else "missing_error")
        if unfinalized
        else item.get("state", "partial" if seen else "missing_error"),
        "reasons": ["tier_status_unfinalized"]
        if unfinalized
        else item.get("reasons", ["tier_status_missing"]),
        "events": len(seen),
        "partial_events": partial,
        "calibration": CALIBRATION if calibration else None,
    }


def check_tiers(bundle, files, identity, selected, refs, read_json):
    spec = selected.get("video_tiers")
    names = {name for name in files if name.startswith(f"{ROOT}/")}
    if spec is None:
        require(not names, "unrequested video tiers")
        return {}
    status = read_json(bundle / STATUS)[0] if STATUS in files else {}
    if status:
        require(
            status.get("schema") == "phase6/video-tiers-v1"
            and status.get("data_role") == "evaluation_only"
            and all(status.get(k) == identity[k] for k in IDENTITY)
            and status.get("nominal_period_us") == 250_000
            and status.get("state") in ("incomplete", "partial", "complete")
            and status.get("mosaic_order") == list(CAMERAS)
            and status.get("mosaic_tile_px") == 128
            and status.get("synthetic_or_repeated_source_frames_used") is False,
            "unrecognized video tier identity or capture provenance",
        )
    for row in optional_rows(bundle, GAPS, files):
        require(
            integer(row.get("world_frame"))
            and integer(row.get("scheduled_slots"))
            and row.get("scope") in ("shared", "camera", "overview")
            and (row["scope"] != "overview" or spec["route_video"])
            and (row["scope"] != "camera" or spec["six_camera_evidence"])
            and row.get("reason")
            and row.get("synthesized") is False
            and row.get("repeated") is False,
            "invalid camera gap disposition",
        )
        clock(row)
    checked = set()
    if spec["route_video"]:
        overview = check_overview(bundle, files, refs, status, checked)
    else:
        require(
            not names & {FRAMES, PTS, VIDEO}
            and status.get("route_video", {}).get("state", "not_requested")
            == "not_requested",
            "unrequested route video",
        )
        overview = {"state": "not_requested"}
    if spec["six_camera_evidence"]:
        detail = check_camera_clips(
            bundle, files, identity, refs, status, checked, read_json
        )
    else:
        require(
            not names & {CALIBRATION, CLIPS}
            and status.get("six_camera_evidence", {}).get("state", "not_requested")
            == "not_requested",
            "unrequested six-camera evidence",
        )
        detail = {"state": "not_requested"}
    require(
        checked
        == {name for name in names if name.endswith((".jpg", ".mkv", ".frame"))},
        "orphan video tier evidence",
    )
    return {"video_tiers": {"route_video": overview, "six_camera_evidence": detail}}
