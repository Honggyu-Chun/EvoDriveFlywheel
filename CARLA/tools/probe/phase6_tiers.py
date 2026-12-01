"""Independent route overview and native-size event camera evidence."""

from collections import Counter
from dataclasses import asdict, dataclass, replace
import hashlib
from io import BytesIO
import json
import math
import re
from time import monotonic_ns
from zipfile import ZIP_STORED, ZipFile

from phase6_evidence import CapturePolicy, EvidenceBuffer, Frame
from phase6_tier_context import (
    CAMERAS,
    auxiliary,
    calibration,
    collect_model,
    neighborhood,
)
from phase6_video import mux_frames


MIB = 1024**2
PERIOD_US = 250_000
TILE = 128
MOSAIC = (3 * TILE, 2 * TILE)
DETAIL = CapturePolicy(ram_bytes=96 * MIB, disk_bytes=256 * MIB)
MISSING_MODEL = {
    "state": "missing",
    "reason": "no PolicyRunner input observed in this sample",
}
CAMERA_CLIPS = "camera-clips.jsonl"
INDEX_DIAGNOSTIC_NODES = 131_072
INDEX_DIAGNOSTIC_DEPTH = 24


class CameraClipEncodingError(ValueError):
    """The camera index row failed before it reached the writer."""


def json_index_diagnostic(row, error):
    """Find an invalid JSON field without copying its payload into the status."""
    message = str(error)
    if message.startswith("Out of range float values"):
        kind = "nonfinite_number"
    elif message == "Circular reference detected":
        kind = "circular_reference"
    elif message.startswith("keys must be str, int, float, bool or None"):
        kind = "unsupported_key_type"
    elif isinstance(error, TypeError) and "is not JSON serializable" in message:
        kind = "unsupported_value_type"
    else:
        return {
            "stage": "json_encode",
            "error_type": type(error).__name__,
            "kind": "unclassified_encoder_error",
            "location": None,
        }

    active = set()
    scanned = 0
    limited = False

    def nonfinite(value):
        if isinstance(value, float) and not math.isfinite(value):
            return (
                "nan"
                if math.isnan(value)
                else "positive_infinity"
                if value > 0
                else "negative_infinity"
            )
        return None

    def visit(value, path):
        nonlocal scanned, limited
        if len(path) > INDEX_DIAGNOSTIC_DEPTH or scanned >= INDEX_DIAGNOSTIC_NODES:
            limited = True
            return None
        scanned += 1
        if kind == "nonfinite_number" and (number := nonfinite(value)):
            return path, number
        if isinstance(value, (dict, list, tuple)):
            identity = id(value)
            if identity in active:
                return (
                    (path, type(value).__name__)
                    if kind == "circular_reference"
                    else None
                )
            active.add(identity)
            try:
                entries = value.items() if isinstance(value, dict) else enumerate(value)
                for key, child in entries:
                    if isinstance(value, dict):
                        if kind == "nonfinite_number" and (number := nonfinite(key)):
                            return (*path, "<key>"), number
                        if kind == "unsupported_key_type" and not isinstance(
                            key, (str, int, float, type(None))
                        ):
                            return (*path, "<key>"), type(key).__name__[:64]
                    found = visit(child, (*path, key))
                    if found is not None or limited:
                        return found
            finally:
                active.remove(identity)
        elif kind == "unsupported_value_type" and not isinstance(
            value, (str, int, float, type(None))
        ):
            return path, type(value).__name__[:64]
        return None

    result = {
        "stage": "json_encode",
        "error_type": type(error).__name__,
        "kind": kind,
        "location": None,
    }
    found = visit(row, ())
    if found is not None:
        path, value_class = found
        location = {
            "path": [
                p[:64]
                if isinstance(p, str) and re.fullmatch(r"[A-Za-z0-9_.:-]+", p[:64])
                else p
                if type(p) is int and 0 <= p < INDEX_DIAGNOSTIC_NODES
                else "<key>"
                for p in path
            ],
            "value_class": value_class,
        }
        if len(path) >= 2 and path[0] == "frames" and type(path[1]) is int:
            frame = row["frames"][path[1]]
            frame_id = frame.get("world_frame") if isinstance(frame, dict) else None
            location["world_frame"] = (
                frame_id
                if type(frame_id) is int and 0 <= frame_id <= 0xFFFFFFFF
                else None
            )
            if (
                path[2:5] == ("capture", "world_context", "actors")
                and len(path) > 5
                and type(path[5]) is int
            ):
                actor = frame["capture"]["world_context"]["actors"][path[5]]
                actor_id = actor.get("actor_id") if isinstance(actor, dict) else None
                location["actor_id"] = (
                    actor_id
                    if type(actor_id) is int and 0 <= actor_id <= 0xFFFFFFFF
                    else None
                )
        result["location"] = location
    result["nodes_examined"] = scanned
    result["scan_limit_reached"] = limited
    return result


@dataclass(frozen=True)
class TierLimits:
    route_frames: int = 1024
    route_frame_bytes: int = 48 * 1024
    route_jpeg_bytes: int = 48 * MIB
    route_video_bytes: int = 48 * MIB
    pack_bytes: int = 2 * MIB
    camera_jpeg_bytes: int = 160 * 1024
    journal_bytes: int = 16 * MIB


def jpeg(cv2, image, quality, cap):
    ok, output = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return output.tobytes() if ok and 0 < output.nbytes <= cap else None


def jwrite(root, name, data):
    draft = root / (name + ".partial")
    with draft.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
        stream.write("\n")
    draft.replace(root / name)


class TierRecorder:
    def __init__(
        self, root, identity, *, overview, cameras, limits=TierLimits(), policy=DETAIL
    ):
        self.root, self.identity, self.limits = root, identity, limits
        self.overview, self.cameras, self.policy = overview, cameras, policy
        self.counts, self.issues = Counter(), Counter()
        self.route_issues, self.camera_issues = set(), set()
        self.journal_bytes = self.route_bytes = 0
        self.route_frames = []
        self.unindexed_camera_clips = []
        self.camera_index_unwritable = False
        self.pending = self.last = self.next_us = None
        self.calibration = None
        self.finished = self.route_capped = False
        root.mkdir()
        if overview:
            (root / "route-jpeg").mkdir()
        self.ring = (
            EvidenceBuffer(root / "camera-packs", policy, self.clip)
            if cameras
            else None
        )
        self.note("incomplete", False)

    def note(self, state, completed, video=None):
        clock = asdict(self.last) if self.last is not None else None
        rows = self.route_frames
        route = {
            "state": "not_requested"
            if not self.overview
            else "complete"
            if (completed and video and not self.route_issues)
            else "partial"
            if rows
            else "missing_error",
            "reasons": sorted(self.route_issues),
            "world_frames_due": self.counts["sample_slots"],
            "frame_count": len(rows),
            "actual_bounds_world_frame": [
                rows[0]["world_frame"],
                rows[-1]["world_frame"],
            ]
            if rows
            else None,
            "actual_bounds_simulation_time_us": [
                rows[0]["simulation_time_us"],
                rows[-1]["simulation_time_us"],
            ]
            if rows
            else None,
            "jpeg_bytes": self.route_bytes,
            "video": video,
        }
        detail = {
            "state": "not_requested"
            if not self.cameras
            else "complete"
            if (completed and not self.camera_issues)
            else "partial",
            "reasons": sorted(self.camera_issues),
            "events": self.counts["camera_clips"],
            "partial_events": self.counts["partial_camera_clips"],
            "jpeg_pack_bytes": self.ring.disk_bytes if self.ring else 0,
            "peak_ring_queue_payload_bytes": self.ring.peak_payload_bytes
            if self.ring
            else 0,
            "peak_ring_frames": self.ring.peak_ring_frames if self.ring else 0,
            "peak_queue_frames": self.ring.peak_queue_frames if self.ring else 0,
            "calibration": self.calibration,
        }
        if self.unindexed_camera_clips:
            detail["unindexed_clips"] = self.unindexed_camera_clips
        jwrite(
            self.root,
            "status.json",
            {
                "schema": "phase6/video-tiers-v1",
                "data_role": "evaluation_only",
                **asdict(self.identity),
                "state": state,
                "evaluator_completed": completed,
                "last_observed_clock": clock,
                "nominal_period_us": PERIOD_US,
                "mosaic_order": list(CAMERAS),
                "mosaic_tile_px": TILE,
                "synthetic_or_repeated_source_frames_used": False,
                "limits": asdict(self.limits),
                "camera_policy": asdict(self.policy) if self.cameras else None,
                "counts": dict(self.counts),
                "issues": dict(self.issues),
                "journal_bytes": self.journal_bytes,
                "route_video": route,
                "six_camera_evidence": detail,
            },
        )

    def emit(self, name, row):
        if name == CAMERA_CLIPS and self.camera_index_unwritable:
            return False
        try:
            line = (
                json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n"
            ).encode()
        except Exception as error:
            if name == CAMERA_CLIPS:
                raise CameraClipEncodingError from error
            raise
        if self.journal_bytes + len(line) > self.limits.journal_bytes:
            self.issues["journal_byte_cap"] += 1
            return False
        self.journal_bytes += len(line)
        try:
            if name == CAMERA_CLIPS:
                self.append_camera_index(line)
            else:
                with (self.root / name).open("ab") as stream:
                    stream.write(line)
        except OSError:
            self.issues["journal_write_error"] += 1
            return False
        return True

    def append_camera_index(self, line):
        with (self.root / CAMERA_CLIPS).open("ab", buffering=0) as stream:
            offset = stream.tell()
            try:
                if stream.write(line) != len(line):
                    raise OSError("short camera index write")
            except OSError:
                try:
                    stream.truncate(offset)
                except OSError:
                    self.camera_index_unwritable = True
                    self.camera_issues.add("camera_clip_index_rollback_failed")
                    self.issues["camera_clip_index_rollback_failed"] += 1
                raise

    def load(self, agent):
        if not self.cameras:
            return
        try:
            data = calibration(agent)
            jwrite(self.root, "calibration.json", {**asdict(self.identity), **data})
            blob = (self.root / "calibration.json").read_bytes()
            self.calibration = {
                "path": "calibration.json",
                "sha256": hashlib.sha256(blob).hexdigest(),
                "bytes": len(blob),
                "state": data["state"],
            }
            if data["state"] != "available":
                self.camera_issues.add("camera_calibration_partial")
        except (OSError, KeyError, AttributeError, TypeError, ValueError) as error:
            reason = f"native calibration unavailable: {type(error).__name__}"
            self.camera_issues.add("calibration_missing")
            self.calibration = {"state": "missing", "reason": reason}

    def due(self, clock):
        return self.next_us is None or clock.simulation_time_us + 1 >= self.next_us

    def stage(self, clock, observation_id, entries):
        if not self.due(clock) or self.route_capped and not self.cameras:
            return
        import cv2
        import numpy as np

        began = monotonic_ns()
        entries = entries or {}
        image_rows, payloads = {}, {}
        mosaic = (
            np.zeros((2 * TILE, 3 * TILE, 3), np.uint8)
            if self.overview and not self.route_capped
            else None
        )
        for k, tag in enumerate(CAMERAS):
            item = entries.get(tag)
            row = {
                "state": "missing",
                "sensor_frame": item[0] if item else None,
                "sensor_time_us": item[2] if item else None,
            }
            image_rows[tag] = row
            if (
                item is None
                or item[0] != clock.world_frame
                or item[2] is None
                or abs(item[2] - clock.simulation_time_us) > 1
            ):
                row["reason"] = (
                    "consumed camera absent or native sensor frame/time does not match world frame"
                )
                continue
            image = item[1]
            if (
                getattr(image, "shape", None) != (384, 384, 4)
                or image.dtype != np.uint8
            ):
                row["reason"] = "invalid native BGRA geometry"
                continue
            bgr = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
            row.update(
                state="observed", source="CARLA callback matched to consumed Agent BGRA"
            )
            if mosaic is not None:
                x, y = (k % 3) * TILE, (k // 3) * TILE
                mosaic[y : y + TILE, x : x + TILE] = cv2.resize(
                    bgr, (TILE, TILE), interpolation=cv2.INTER_AREA
                )
            if self.cameras:
                raw = np.ascontiguousarray(image)
                row.update(
                    raw_bgra_bytes=int(raw.nbytes),
                    raw_bgra_sha256=hashlib.sha256(raw).hexdigest(),
                )
                encoded = jpeg(cv2, bgr, 95, self.limits.camera_jpeg_bytes)
                if encoded:
                    name = f"{tag}.jpg"
                    payloads[name] = encoded
                    row["detail"] = {
                        "path": name,
                        "bytes": len(encoded),
                        "sha256": hashlib.sha256(encoded).hexdigest(),
                    }
                else:
                    row["detail"] = {
                        "state": "missing",
                        "reason": "native-size JPEG encoding or byte cap",
                    }
        route_rows = (
            {
                tag: {
                    k: val
                    for k, val in row.items()
                    if k not in ("detail", "raw_bgra_bytes", "raw_bgra_sha256")
                }
                for tag, row in image_rows.items()
            }
            if mosaic is not None
            else None
        )
        observed = sum(row["state"] == "observed" for row in image_rows.values())
        route_image = (
            jpeg(cv2, mosaic, 70, self.limits.route_frame_bytes)
            if mosaic is not None and observed
            else None
        )
        self.pending = {
            "clock": clock,
            "observation_id": observation_id,
            "image_rows": image_rows,
            "route_rows": route_rows,
            "route_image": route_image,
            "payloads": payloads,
            "model": MISSING_MODEL,
            "prediction_id": None,
            "auxiliary": {
                "state": "missing",
                "reason": "no returned Prediction observed in this sample",
            },
            "context": {
                "state": "missing",
                "reason": "world context not observed for this frame",
            },
            "camera_encode_us": (monotonic_ns() - began) // 1000,
        }

    def context(self, snapshot, world, ego_id, lane, town):
        if self.cameras and self.pending is not None:
            self.pending["context"] = neighborhood(snapshot, world, ego_id, lane, town)

    def model(self, batch):
        if self.cameras and self.pending is not None:
            start = monotonic_ns()
            fields, rgb_png = collect_model(batch)
            self.pending["model"] = {
                **fields,
                "capture_us": (monotonic_ns() - start) // 1000,
            }
            if rgb_png is not None:
                self.pending["payloads"]["model-rgb.png"] = rgb_png

    def prediction(self, identifier, value, agent):
        if self.cameras and self.pending is not None:
            self.pending["prediction_id"] = identifier
            self.pending["auxiliary"] = auxiliary(value, agent)

    def gap(self, clock, reason, *, scheduled_slots=1, scope="shared"):
        self.issues[reason] += 1
        if self.overview and scope != "camera":
            self.route_issues.add(reason)
        if self.cameras and scope != "overview":
            self.camera_issues.add(reason)
        self.emit(
            "gaps.jsonl",
            {
                **asdict(clock),
                "reason": reason,
                "scope": scope,
                "scheduled_slots": scheduled_slots,
                "synthesized": False,
                "repeated": False,
            },
        )

    def tick(self, clock, applied, reason):
        previous = self.last
        if previous is not None:
            if (clock.world_frame, clock.simulation_time_us, clock.route_time_us) == (
                previous.world_frame,
                previous.simulation_time_us,
                previous.route_time_us,
            ):
                return
            if any(
                getattr(clock, key) <= getattr(previous, key)
                for key in ("world_frame", "simulation_time_us", "route_time_us")
            ):
                self.gap(clock, "world_clock_order", scheduled_slots=0)
                return
        self.last = clock
        if not self.due(clock):
            return
        target = self.next_us if self.next_us is not None else clock.simulation_time_us
        slots = (clock.simulation_time_us + 1 - target) // PERIOD_US
        self.next_us = target + (slots + 1) * PERIOD_US
        self.counts["sample_slots"] += slots + 1
        if slots:
            self.gap(clock, "scheduled_world_clock_gap", scheduled_slots=slots)
        item, self.pending = self.pending, None
        if self.route_capped:
            self.gap(clock, "overview_cap_remaining", scope="overview")
        if item is None or item["clock"] != replace(
            clock, monotonic_time_ns=item["clock"].monotonic_time_ns
        ):
            if not (self.route_capped and not self.cameras):
                self.gap(clock, "sampled_frame_unavailable_or_clock_changed")
            return
        self.counts["observed_samples"] += 1
        if self.overview and not self.route_capped:
            self.save_overview(clock, item)
        if self.cameras:
            try:
                self.save_camera_sample(clock, item, applied, reason)
            except Exception as error:
                self.gap(
                    clock,
                    f"camera_pack_capture_failed:{type(error).__name__}",
                    scope="camera",
                )

    def save_overview(self, clock, item):
        data = item["route_image"]
        if not data:
            self.gap(clock, "overview_camera_or_jpeg_unavailable", scope="overview")
            return
        if (
            len(self.route_frames) >= self.limits.route_frames
            or self.route_bytes + len(data) > self.limits.route_jpeg_bytes
        ):
            self.route_capped = True
            self.gap(clock, "overview_storage_cap", scope="overview")
            return
        tag = f"{clock.world_frame}.jpg"
        target = self.root / "route-jpeg" / tag
        self.route_bytes += len(data)
        try:
            temp = target.with_suffix(".jpg.partial")
            with temp.open("xb") as stream:
                stream.write(data)
            temp.replace(target)
        except OSError:
            self.gap(clock, "overview_jpeg_write_error", scope="overview")
            return
        missing_tiles = [
            tag
            for tag, value in item["route_rows"].items()
            if value["state"] != "observed"
        ]
        if missing_tiles:
            self.route_issues.add("blank_missing_camera_tiles")
        row = {
            "world_frame": clock.world_frame,
            "simulation_time_us": clock.simulation_time_us,
            "route_time_us": clock.route_time_us,
            "path": tag,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "capture": {
                "observation_id": item["observation_id"],
                "cameras": item["route_rows"],
                "missing_tiles": missing_tiles,
                "synthetic_frame": False,
                "repeated_frame": False,
                "gap_from_previous_simulation_us": None
                if not self.route_frames
                else clock.simulation_time_us
                - self.route_frames[-1]["simulation_time_us"],
                "camera_encode_us": item["camera_encode_us"],
            },
        }
        if self.emit("route-frames.jsonl", row):
            self.route_frames.append(row)
        else:
            self.gap(clock, "overview_raw_index_failed", scope="overview")

    def save_camera_sample(self, clock, item, applied, reason):
        payloads, images = item["payloads"], item["image_rows"]
        missing = [
            tag
            for tag, row in images.items()
            if row.get("detail", {}).get("path") is None
        ]
        if not any(tag.endswith(".jpg") for tag in payloads):
            self.gap(
                clock, "native_camera_pack_has_no_observed_cameras", scope="camera"
            )
            return

        def encode():
            data = BytesIO()
            with ZipFile(data, "w", compression=ZIP_STORED) as archive:
                from zipfile import ZipInfo

                for name, payload in sorted(payloads.items()):
                    archive.writestr(ZipInfo(name), payload)
            return data.getvalue()

        packed = encode()
        if (
            len(packed) > self.limits.pack_bytes
            and payloads.pop("model-rgb.png", None) is not None
        ):
            rgb = item["model"]["fields"]["rgb"]
            for field in ("path", "encoding", "payload_sha256", "payload_bytes"):
                rgb.pop(field)
            rgb.update(
                state="digest_only",
                reason="combined camera pack exceeds its byte budget",
            )
            packed = encode()
        if len(packed) > self.limits.pack_bytes:
            self.gap(clock, "native_camera_pack_byte_cap", scope="camera")
            return
        meta = {
            "observation_id": item["observation_id"],
            "cameras": images,
            "missing_cameras": missing,
            "applied_control": applied,
            "applied_control_missing_reason": reason,
            "generated_prediction_id": item["prediction_id"],
            "model_input": item["model"],
            "auxiliary": item["auxiliary"],
            "world_context": item["context"],
            "calibration": self.calibration
            or {"state": "missing", "reason": "Agent calibration unavailable"},
            "camera_encode_us": item["camera_encode_us"],
            "synthetic_frame": False,
            "repeated_frame": False,
        }
        if not self.ring.capture(
            Frame(
                clock.world_frame,
                clock.simulation_time_us,
                clock.route_time_us,
                packed,
                meta,
            )
        ):
            self.gap(clock, "camera_ring_sample_dropped", scope="camera")

    def request(self, clip_id, signal):
        if self.ring is not None:
            self.ring.request(
                clip_id, signal["actor_id"], signal["route_time_us"], signal=signal
            )

    def unindexed_clip(self, row, reason, diagnostic=None):
        self.camera_issues.add(reason)
        self.issues[reason] += 1
        self.counts["unindexed_camera_clips"] += 1
        if len(self.unindexed_camera_clips) < self.policy.candidates:
            frames = row["frames"]
            signal = row.get("signal")
            event_id = signal.get("event_id") if isinstance(signal, dict) else None
            self.unindexed_camera_clips.append(
                {
                    "clip_id": row["event_id"],
                    "event_id": event_id
                    if isinstance(event_id, str) and len(event_id) <= 256
                    else None,
                    "reason": reason,
                    "capture_partial_reasons": row["partial_reasons"],
                    "retained_pack_count": len(frames),
                    "retained_pack_bytes": sum(frame["bytes"] for frame in frames),
                    "actual_bounds_world_frame": [
                        frames[0]["world_frame"],
                        frames[-1]["world_frame"],
                    ]
                    if frames
                    else None,
                }
            )
            if diagnostic is not None:
                self.unindexed_camera_clips[-1]["diagnostic"] = diagnostic
        else:
            self.camera_issues.add("camera_clip_failure_details_cap")

    def clip_record(self, row):
        partial = set(row["partial_reasons"])
        for frame in row["frames"]:
            capture = frame["capture"]
            if capture["missing_cameras"]:
                partial.add("camera_coverage_incomplete")
            if capture["applied_control"] is None:
                partial.add("same_frame_applied_reference_missing")
            if capture["world_context"]["state"] == "missing":
                partial.add("world_context_missing")
            if capture["model_input"]["state"] == "missing":
                partial.add("model_input_not_observed")
            if capture["calibration"]["state"] != "available":
                partial.add("camera_calibration_incomplete")
        return {
            "clip_id": row["event_id"],
            **row,
            "event_id": row["signal"]["event_id"],
            "state": "partial" if partial else "complete",
            "partial_reasons": sorted(partial),
        }

    def clip(self, row):
        self.counts["camera_clip_attempts"] += 1
        try:
            child = self.clip_record(row)
        except Exception as error:
            self.unindexed_clip(
                row, f"camera_clip_metadata_failed:{type(error).__name__}"
            )
            return
        try:
            indexed = self.emit(CAMERA_CLIPS, child)
        except CameraClipEncodingError as error:
            cause = error.__cause__
            error_type = type(cause).__name__
            try:
                diagnostic = json_index_diagnostic(child, cause)
            except Exception:
                diagnostic = {
                    "stage": "json_encode",
                    "error_type": error_type,
                    "kind": "diagnostic_unavailable",
                    "location": None,
                }
            self.unindexed_clip(
                row, f"camera_clip_index_failed:{error_type}", diagnostic
            )
            return
        except Exception as error:
            error_type = type(error).__name__
            self.unindexed_clip(
                row,
                f"camera_clip_index_failed:{error_type}",
                {"stage": "index_append", "error_type": error_type},
            )
            return
        if not indexed:
            self.unindexed_clip(row, "camera_clip_index_unavailable")
            return
        self.counts["camera_clips"] += 1
        partial = bool(child["partial_reasons"])
        if partial:
            self.camera_issues.add("one_or_more_partial_clips")
        self.counts["partial_camera_clips"] += partial

    def finalize_cameras(self, *, flush=False):
        if self.ring is not None and self.last is not None:
            try:
                self.ring.finalize(self.last.route_time_us, flush=flush)
            except Exception as error:
                reason = f"camera_buffer_finalize_failed:{type(error).__name__}"
                self.issues[reason] += 1
                self.camera_issues.add(reason)

    def progress(self):
        self.finalize_cameras()

    def finish(self, completed):
        if self.finished:
            return
        self.finished = True
        if not completed:
            if self.overview:
                self.route_issues.add("evaluator_not_terminal")
            if self.cameras:
                self.camera_issues.add("evaluator_not_terminal")
        self.finalize_cameras(flush=True)
        if self.cameras and self.calibration is None:
            self.camera_issues.add("calibration_missing")
        video = None
        if self.overview and self.route_frames:
            try:
                video, mapping = mux_frames(
                    self.root / "route.mkv",
                    self.root / "route-jpeg",
                    self.route_frames,
                    nominal_hz=4,
                    byte_limit=self.limits.route_video_bytes,
                    dimensions=MOSAIC,
                )
                for row in mapping:
                    if not self.emit("route-pts.jsonl", row):
                        self.route_issues.add("route_pts_index_partial")
                        break
            except (ValueError, OSError, RuntimeError) as error:
                self.route_issues.add(f"route_mux_or_pts_failed:{type(error).__name__}")
        if self.overview and not self.route_frames:
            self.route_issues.add("no_route_frames_captured")
        state = (
            "complete"
            if completed
            and not (self.route_issues or self.camera_issues or self.issues)
            else "partial"
        )
        self.note(state, completed, video)
