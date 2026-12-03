"""Discovery and cross-reference validation for the existing SIM evidence layout."""

from dataclasses import dataclass
import hashlib
import math
import re

from phase6_export_validation import (
    IDENTITY,
    clock,
    integer,
    key,
    message_sha,
    require,
    rows,
    video_packets,
)
from probe.phase6_evidence import (
    FRONT_CANDIDATE_WINDOW,
    CapturePolicy,
    candidate_pre_anchor,
    signal_clock,
)
from probe.phase6_records import ROUTE_TIMEOUT_SOURCE, ROUTE_TIMEOUT_TYPE


ROOT = "phase6-evidence"
SIGNALS, DROPS = f"{ROOT}/signals.jsonl", f"{ROOT}/drops.jsonl"
RAW_CLIPS, CLIPS = f"{ROOT}/clip-jpeg.jsonl", f"{ROOT}/clips.jsonl"
RAW_REFERENCE, PTS = f"{ROOT}/reference-jpeg.jsonl", f"{ROOT}/reference-pts.jsonl"
STATUS, REFERENCE, VIDEO = (
    f"{ROOT}/{name}" for name in ("status.json", "reference.json", "reference.mkv")
)
CLIP_ID = re.compile(r"[a-f0-9]{64}")
FRONT_CLIP = CapturePolicy()
OFFICIAL_TRIGGERS = {
    "COLLISION_STATIC",
    "COLLISION_VEHICLE",
    "COLLISION_PEDESTRIAN",
    "TRAFFIC_LIGHT_INFRACTION",
    "STOP_INFRACTION",
    "OUTSIDE_ROUTE_LANES_INFRACTION",
    "SCENARIO_TIMEOUT",
    ROUTE_TIMEOUT_TYPE,
    "YIELD_TO_EMERGENCY_VEHICLE",
    "VEHICLE_BLOCKED",
    "ROUTE_DEVIATION",
}


def path_for(filename, match, directory=ROOT):
    require(
        isinstance(filename, str) and re.fullmatch(match, filename),
        "invalid media path",
    )
    return f"{directory}/{filename}"


def optional_rows(root, name, inventory):
    return rows(root / name) if name in inventory else ()


def reference_video_declared(summary):
    return bool(
        summary.get("video")
        and "reference_pts_index_partial" not in summary.get("partial_reasons", [])
    )


def evidence_sources(attempt, read_json):
    sources = {}
    for name in (SIGNALS, DROPS, RAW_CLIPS, CLIPS, RAW_REFERENCE, STATUS, REFERENCE):
        file = attempt / name
        if file.exists() or file.is_symlink():
            sources[name] = file

    def add(name):
        sources[name] = attempt / name

    for clip in optional_rows(attempt, RAW_CLIPS, sources):
        for frame in clip["frames"]:
            add(
                path_for(
                    frame["path"], r"[a-f0-9]{64}-[0-9]+\.frame", f"{ROOT}/clip-jpeg"
                )
            )
    for clip in optional_rows(attempt, CLIPS, sources):
        if clip.get("video") is not None:
            add(path_for(clip["video"]["path"], r"[a-f0-9]{64}\.mkv"))
    for frame in optional_rows(attempt, RAW_REFERENCE, sources):
        add(path_for(frame["path"], r"[0-9]+\.jpg", f"{ROOT}/reference-jpeg"))
    if REFERENCE in sources and reference_video_declared(
        read_json(sources[REFERENCE])[0]
    ):
        add(VIDEO)
        add(PTS)
    return sources


@dataclass
class WarningEpisode:
    candidate: dict
    last_clock: tuple
    detected: dict | None = None
    recovery_seen: bool = False
    ended: dict | None = None


class WarningLifecycle:
    """Validate each Level B episode in journal order, including valid prefixes."""

    def __init__(self):
        self.episodes = {}

    def add(self, signal):
        event = key(signal.get("event_id"))
        actor, phase = signal.get("actor_id"), signal.get("phase")
        stamp = signal_clock(signal)
        onset = signal.get("onset_route_time_us")
        require(
            signal.get("level") == "B"
            and integer(actor)
            and phase in ("candidate", "detected", "recovery_candidate", "ended")
            and stamp is not None
            and integer(onset),
            "unknown or invalid risk trigger",
        )
        source = signal["source"].get("kind")
        reason = signal.get("reason") if phase == "ended" else None
        flush = phase == "ended" and reason == "route_ended_before_resolution"
        require(
            source
            == (
                "route_observation_ended" if flush else "carla_active_scenario_snapshot"
            ),
            "invalid risk trigger source for lifecycle phase",
        )
        episode = self.episodes.get(event)
        if phase == "candidate":
            require(
                episode is None and onset == stamp[-1],
                "duplicate risk candidate or invalid candidate onset",
            )
            episode = WarningEpisode(signal, stamp)
            self.episodes[event] = episode
            return episode
        require(
            episode is not None and episode.candidate["actor_id"] == actor,
            "trigger lacks matching observed risk candidate",
        )
        require(episode.ended is None, "risk trigger follows terminal phase")
        require(
            onset == episode.candidate["onset_route_time_us"],
            "risk trigger lacks a bounded observed candidate onset match",
        )
        budget_end = phase == "ended" and reason == "actor_state_budget"
        same_tick = stamp == episode.last_clock
        require(
            (same_tick and (budget_end or flush))
            or all(a > b for a, b in zip(stamp, episode.last_clock, strict=True)),
            "risk trigger clocks must advance together",
        )
        if phase == "detected":
            require(episode.detected is None, "duplicate risk detection")
            episode.detected = signal
        elif phase == "recovery_candidate":
            require(episode.detected is not None, "risk recovery precedes detection")
            episode.recovery_seen = True
        else:
            require(
                flush
                or reason == "evidence_gap_or_inapplicable"
                or (reason == "persistence_not_met" and episode.detected is None)
                or (budget_end and same_tick and episode.detected is None)
                or (reason == "recovery_confirmed" and episode.recovery_seen),
                "invalid terminal reason for risk trigger lifecycle",
            )
            episode.ended = signal
        episode.last_clock = stamp
        return episode


def check_signals(bundle, files, refs, *, candidate_window):
    detected, onsets = {}, {}
    lifecycle = WarningLifecycle()
    for signal in optional_rows(bundle, SIGNALS, files):
        event, phase = key(signal.get("event_id")), signal.get("phase")
        source = signal.get("source")
        actor = signal.get("actor_id")
        require(
            isinstance(source, dict)
            and integer(signal.get("route_time_us"))
            and signal["route_time_us"] == source.get("route_time_us")
            and (actor is None or integer(actor)),
            "invalid trigger clock, actor, or source",
        )
        frame = refs.frame(source)
        if signal.get("level") == "A":
            official = refs.first_events.get(event)
            require(
                phase == "detected"
                and official is not None
                and source.get("kind")
                == (
                    ROUTE_TIMEOUT_SOURCE
                    if official["event_type"] == ROUTE_TIMEOUT_TYPE
                    else "bench2drive_traffic_event"
                )
                and signal.get("event_type") in OFFICIAL_TRIGGERS
                and signal["event_type"] == official["event_type"]
                and message_sha(source.get("message")) == official["message_sha256"]
                and actor == official.get("actor_id")
                and frame == official["first_seen_world_frame"]
                and (
                    official["event_type"] != ROUTE_TIMEOUT_TYPE
                    or source.get("occurred_time_missing_reason")
                    == official.get("occurred_time_missing_reason")
                )
                and all(
                    source.get(k) == official.get(k)
                    for k in (
                        "original_event_key",
                        "criterion",
                        "native_event_id",
                        "occurred_world_frame",
                        "occurred_simulation_time_us",
                        "occurred_route_time_us",
                    )
                ),
                "official trigger lacks matching source event",
            )
        else:
            episode = lifecycle.add(signal)
            if phase == "candidate":
                require(source.get("applicable") is True, "inapplicable risk candidate")
            if phase == "detected":
                require(
                    source.get("kind") == "carla_active_scenario_snapshot"
                    and source.get("applicable") is True,
                    "unproven risk detection",
                )
                if candidate_window:
                    onset = candidate_pre_anchor(episode.candidate, signal)
                    require(
                        onset is not None,
                        "front clip lacks a bounded observed candidate onset",
                    )
                    onsets[event] = onset
            if phase in ("candidate", "detected"):
                gap, closing = source.get("gap_m"), source.get("closing_mps")
                ttc = signal.get("ttc_s")
                scenario = source.get("scenario_id")
                require(
                    isinstance(scenario, str)
                    and refs.active_actor(scenario, frame, actor)
                    and all(
                        type(v) in (int, float) and v > 0 for v in (gap, closing, ttc)
                    )
                    and math.isclose(ttc, gap / closing, rel_tol=1e-9)
                    and integer(signal.get("onset_route_time_us"))
                    and signal["onset_route_time_us"] <= signal["route_time_us"],
                    "risk trigger lacks active Actor or matched TTC evidence",
                )
        if phase == "detected":
            require(event not in detected, "duplicate trigger detection")
            detected[event] = signal
    return detected, onsets


def media_facts(files, name, row, checked):
    require(
        name in files
        and all(row.get(k) == files[name][k] for k in ("bytes", "sha256")),
        f"undeclared or mismatched media: {name}",
    )
    checked.add(name)


def record_order(previous, row):
    actual = (row["world_frame"], *clock(row))
    require(
        all(a > b for a, b in zip(actual, previous)),
        "media frame order or clock reversed",
    )
    return actual


def check_clips(bundle, files, refs, detected, onsets, checked):
    sources, published = {}, set()
    for clip in optional_rows(bundle, RAW_CLIPS, files):
        clip_id = clip.get("clip_id")
        signal = detected.get(clip.get("event_id"))
        require(
            isinstance(clip_id, str)
            and CLIP_ID.fullmatch(clip_id)
            and clip_id not in sources
            and signal is not None
            and hashlib.sha256(signal["event_id"].encode()).hexdigest() == clip_id
            and signal == clip.get("signal")
            and clip.get("actor_id") == signal.get("actor_id"),
            "clip identity or trigger reference mismatch",
        )
        trigger_time = signal["route_time_us"]
        anchor = onsets.get(clip["event_id"], trigger_time)
        start, end = anchor - FRONT_CLIP.pre_us, trigger_time + FRONT_CLIP.post_us
        require(
            (
                clip.get("requested_start_route_time_us"),
                clip.get("requested_end_route_time_us_exclusive"),
            )
            == (start, end),
            "clip window differs from declared live policy",
        )
        # The request end is exclusive, and the sampler accepts up to 1 µs early.
        frame_limit = (
            (end - start - 1) // (FRONT_CLIP.sample_period_us - 1) + 1
            if clip["event_id"] in onsets
            else 61
        )
        frames = clip.get("frames")
        require(
            isinstance(frames, list) and len(frames) <= frame_limit,
            "unsupported clip frame count",
        )
        previous = (-1, -1, -1)
        for row in frames:
            frame = refs.capture(row)
            previous = record_order(previous, row)
            require(
                start <= row["route_time_us"] < end
                and row.get("path") == f"{clip_id}-{frame}.frame",
                "clip frame outside its requested window or path",
            )
            media_facts(files, f"{ROOT}/clip-jpeg/{row['path']}", row, checked)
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
            "clip actual range differs",
        )
        # Keep only small frame keys and digests for cross-index validation.
        sources[clip_id] = (
            {
                k: clip.get(k)
                for k in (
                    "event_id",
                    "actor_id",
                    "signal",
                    "actual_first_route_time_us",
                    "actual_last_route_time_us",
                    "requested_start_route_time_us",
                    "requested_end_route_time_us_exclusive",
                )
            },
            {
                row["world_frame"]: (row["path"], row["bytes"], row["sha256"])
                for row in frames
            },
            frame_limit,
        )
    partial = 0
    for clip in optional_rows(bundle, CLIPS, files):
        clip_id = clip.get("clip_id")
        require(
            clip_id in sources and clip_id not in published,
            "missing or duplicate source clip",
        )
        published.add(clip_id)
        source, original, frame_limit = sources[clip_id]
        require(
            all(clip.get(k) == value for k, value in source.items())
            and clip.get("captured_frames") == len(original)
            and clip.get("jpeg_index") == "clip-jpeg.jsonl",
            "clip journals disagree",
        )
        reasons, state = clip.get("partial_reasons"), clip.get("state")
        require(
            isinstance(reasons, list)
            and state == ("partial" if reasons else "complete"),
            "invalid clip partial disposition",
        )
        spec, mapping = clip.get("video"), clip.get("pts")
        require(
            isinstance(mapping, list) and len(mapping) <= frame_limit,
            "invalid clip PTS mapping",
        )
        if spec is None:
            require(
                not mapping and state == "partial",
                "missing clip video lacks partial disposition",
            )
            partial += 1
            continue
        require(
            isinstance(spec, dict)
            and spec.get("path") == f"{clip_id}.mkv"
            and spec.get("nominal_hz") == 4
            and len(mapping) == len(original),
            "invalid clip video declaration",
        )
        path = f"{ROOT}/{clip_id}.mkv"
        media_facts(files, path, spec, checked)
        for row in mapping:
            frame = refs.capture(row)
            require(
                original.get(frame)
                == (row.get("path"), row.get("bytes"), row.get("sha256")),
                "clip PTS maps to unindexed captured frame",
            )
        require(
            [row["world_frame"] for row in mapping] == list(original),
            "clip PTS frame order differs",
        )
        video_packets(bundle / path, iter(mapping), spec)
        partial += int(state == "partial")
    require(published <= sources.keys(), "published clip outside source index")
    return len(sources), len(published), partial


def check_reference(bundle, files, refs, checked, read_json):
    raw = {}
    previous = (-1, -1, -1)
    for row in optional_rows(bundle, RAW_REFERENCE, files):
        frame = refs.capture(row)
        previous = record_order(previous, row)
        require(
            row.get("path") == f"{frame}.jpg" and len(raw) < 4096,
            "invalid full reference frame path or cap",
        )
        media_facts(files, f"{ROOT}/reference-jpeg/{frame}.jpg", row, checked)
        raw[frame] = (row["path"], row["bytes"], row["sha256"])
    if REFERENCE not in files:
        require(
            VIDEO not in files and PTS not in files, "unverified full reference video"
        )
        return len(raw), "missing_error"
    summary = read_json(bundle / REFERENCE)[0]
    reasons = summary.get("partial_reasons")
    require(
        isinstance(reasons, list)
        and summary.get("state") == ("partial" if reasons else "complete")
        and summary.get("captured_frames") == len(raw)
        and integer(summary.get("frames_due"))
        and summary["frames_due"] >= len(raw)
        and summary.get("jpeg_index") == "reference-jpeg.jsonl",
        "invalid reference capture disposition",
    )
    expected_bounds = (next(iter(raw)), next(reversed(raw))) if raw else (None, None)
    bounds = tuple(
        refs.capture(summary[name]) if summary.get(name) is not None else None
        for name in ("actual_first", "actual_last")
    )
    require(bounds == expected_bounds, "full reference actual range differs")
    if not reference_video_declared(summary):
        require(
            VIDEO not in files and PTS not in files and summary["state"] == "partial",
            "unsealed reference video requires partial disposition",
        )
        return len(raw), "partial"
    spec = summary["video"]
    require(
        summary.get("pts_index") == "reference-pts.jsonl"
        and PTS in files
        and isinstance(spec, dict)
        and spec.get("path") == "reference.mkv"
        and spec.get("nominal_hz") == 20
        and spec.get("frames") == len(raw),
        "unpaired reference MKV/PTS",
    )
    media_facts(files, VIDEO, spec, checked)

    def mapping():
        for frame, row in zip(raw, rows(bundle / PTS), strict=True):
            require(
                frame == refs.capture(row)
                and raw[frame]
                == (row.get("path"), row.get("bytes"), row.get("sha256")),
                "full reference PTS differs from captured frame",
            )
            yield row

    video_packets(bundle / VIDEO, mapping(), spec)
    return len(raw), summary["state"]


def check_evidence(
    bundle, files, identity, profile, refs, read_json, *, candidate_producer=None
):
    details, ref = profile["mode"] == "full", profile["full_reference"]
    names = {n for n in files if n.startswith(f"{ROOT}/")}
    if not (details or ref):
        require(not names, "undeclared evidence is outside the selected profile")
        return {
            "state": "not_requested",
            "reason": "mode_has_no_media",
            "clip_media": "not_requested",
            "full_reference": "not_requested",
        }
    status = read_json(bundle / STATUS)[0] if STATUS in files else {}
    candidate_window = "front_clip_window" in status
    if candidate_window:
        require(
            details and status["front_clip_window"] == FRONT_CANDIDATE_WINDOW,
            "unknown front clip window contract",
        )
    if status and details and candidate_producer is not None:
        require(
            candidate_window == candidate_producer,
            "front clip window differs from capture producer",
        )
    if status:
        require(
            status.get("schema") == "phase6/evidence-v1"
            and status.get("data_role") == "evaluation_only"
            and all(status.get(k) == identity[k] for k in IDENTITY)
            and status.get("details") is details
            and status.get("full_reference") is ref
            and status.get("state") in ("incomplete", "partial", "complete"),
            "evidence status has wrong attempt or mode",
        )
        last = status.get("last_observed_clock")
        if status["state"] == "complete":
            require(
                isinstance(last, dict), "completed evidence has no last world clock"
            )
        if isinstance(last, dict) and (
            last.get("world_frame") in refs.frames or status["state"] == "complete"
        ):
            refs.frame(last)
    for row in optional_rows(bundle, DROPS, files):
        require(
            integer(row.get("world_frame")) and row.get("reason"),
            "drop lacks an observed frame or reason",
        )
        clock(
            row
        )  # A drop may explicitly refer to a frame excluded from the valid observations.
        require(
            type(row.get("clip_sample")) is bool
            and type(row.get("reference_sample")) is bool
            and (details or not row["clip_sample"])
            and (ref or not row["reference_sample"]),
            "drop profile mismatch",
        )
    checked = set()
    detected, onsets = (
        check_signals(bundle, files, refs, candidate_window=candidate_window)
        if details
        else ({}, {})
    )
    used, published, partial = (
        check_clips(bundle, files, refs, detected, onsets, checked)
        if details
        else (0, 0, 0)
    )
    frames, ref_state = (
        check_reference(bundle, files, refs, checked, read_json)
        if ref
        else (0, "not_requested")
    )
    media = {n for n in names if n.endswith((".jpg", ".frame", ".mkv"))}
    require(checked == media, "unreferenced or unrequested media")
    require(
        details or not (names & {SIGNALS, RAW_CLIPS, CLIPS}),
        "unrequested clip journals",
    )
    require(
        ref or not (names & {REFERENCE, RAW_REFERENCE, PTS}),
        "unrequested reference journals",
    )
    if details and status.get("state") == "complete":
        expected_official = {
            event
            for event, row in refs.first_events.items()
            if row["event_type"] in OFFICIAL_TRIGGERS
        }
        require(
            expected_official <= detected.keys()
            and len(detected) == used == published
            and partial == 0,
            "complete capture is missing official trigger evidence",
        )
    clip_state = (
        "not_requested"
        if not details
        else "partial"
        if partial or used != published or detected and not used
        else "available"
        if published
        else "no_records"
        if status.get("state") == "complete"
        else "missing_error"
    )
    complete = status.get("state") == "complete" and (
        not ref or ref_state == "complete"
    )
    state = "complete" if complete else "partial" if names else "missing_error"
    return {
        "state": state,
        "reason": None
        if complete
        else "adapter_reported_partial_or_incomplete"
        if status
        else "adapter_status_missing",
        "clip_media": clip_state,
        "full_reference": ref_state,
        "detections": len(detected),
        "source_clips": used,
        "published_clip_rows": published,
        "reference_frames": frames,
    }
