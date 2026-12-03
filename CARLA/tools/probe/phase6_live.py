"""Opt-in capture from a consumed sensor and the matching evaluator tick."""

from collections import Counter
from dataclasses import asdict, dataclass, replace
import hashlib
import json
from math import isfinite
from time import monotonic_ns

from phase6_evidence import (
    CANDIDATE_PRE_EXTENSION_US,
    FRONT_CANDIDATE_WINDOW,
    RISK_POLICY,
    CapturePolicy,
    EvidenceBuffer,
    Frame,
    TriggerCandidates,
    candidate_pre_anchor,
    signal_clock,
)
from phase6_video import VideoByteCap, mux_frames


SENSOR = "rgb_2"  # Pinned LEAD's PCAM_F0, before the model's own JPEG round-trip.
BASE_CLIP_POLICY = CapturePolicy(ram_bytes=8 * 2**20)
LIVE_POLICY = replace(
    BASE_CLIP_POLICY,
    # The inclusive pre-history spans at most 43 slots even with the 1 µs cadence tolerance.
    ring_frames=(BASE_CLIP_POLICY.pre_us + CANDIDATE_PRE_EXTENSION_US)
    // (BASE_CLIP_POLICY.sample_period_us - 1)
    + 1,
)


@dataclass(frozen=True)
class Limits:
    frame_bytes: int = 64 * 2**10
    reference_frames: int = 4096
    reference_jpeg_bytes: int = 256 * 2**20
    reference_video_bytes: int = 256 * 2**20
    clip_video_bytes: int = 64 * 2**20
    journal_bytes: int = 16 * 2**20


def jpeg(image):
    import cv2

    if image is None or image.shape != (384, 384, 4) or image.dtype.name != "uint8":
        raise ValueError("Expected the pinned CARLA BGRA camera")
    start = monotonic_ns()
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return encoded.tobytes(), (monotonic_ns() - start) // 1000


class EvidenceAdapter:
    def __init__(
        self,
        root,
        identity,
        *,
        details,
        full_reference,
        limits=Limits(),
        policy=LIVE_POLICY,
        tier_events=None,
    ):
        self.root, self.identity = root, identity
        self.details, self.full_reference = details, full_reference
        self.limits, self.policy = limits, policy
        self.tier_events = tier_events
        self.pending = self.last_tick = self.next_sample_us = None
        self.apply_frame = self.apply_row = None
        self.apply_count = 0
        self.issues, self.reference_issues, self.counts = Counter(), set(), Counter()
        self.journal_bytes = self.reference_bytes = self.clip_video_bytes = 0
        self.reference_frames = []
        self.reference_capped = self.finished = False
        self.signal_context = None
        self.candidate_signals = {}
        self.root.mkdir()
        self.status("incomplete", False)
        self.buffer = (
            EvidenceBuffer(
                root / "clip-jpeg",
                policy,
                self.stage_clip,
                pre_extension_us=CANDIDATE_PRE_EXTENSION_US,
            )
            if details
            else None
        )
        self.triggers = TriggerCandidates(RISK_POLICY, self.signal) if details else None
        if full_reference:
            (root / "reference-jpeg").mkdir()

    def status(self, state, evaluator_completed):
        buffer = getattr(self, "buffer", None)
        data = {
            "schema": "phase6/evidence-v1",
            "data_role": "evaluation_only",
            **asdict(self.identity),
            "state": state,
            "evaluator_completed": evaluator_completed,
            "details": self.details,
            "full_reference": self.full_reference,
            "camera": SENSOR,
            "limits": asdict(self.limits),
            "clip_policy": asdict(self.policy) if self.details else None,
            **({"front_clip_window": FRONT_CANDIDATE_WINDOW} if self.details else {}),
            "risk_policy": asdict(RISK_POLICY) if self.details else None,
            "issues": dict(self.issues),
            "counts": dict(self.counts),
            "clip_jpeg_bytes": buffer.disk_bytes if buffer else 0,
            "clip_video_bytes": self.clip_video_bytes,
            "journal_bytes": self.journal_bytes,
            "peaks": {
                "ring_frames": buffer.peak_ring_frames if buffer else 0,
                "queue_frames": buffer.peak_queue_frames if buffer else 0,
                "payload_bytes": buffer.peak_payload_bytes if buffer else 0,
            },
            "last_observed_clock": asdict(self.last_tick) if self.last_tick else None,
        }
        self.write_json("status.json", data)

    def write_json(self, name, data):
        pending = self.root / (name + ".partial")
        with pending.open("w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, allow_nan=False)
            stream.write("\n")
        pending.replace(self.root / name)

    def append(self, name, data):
        line = (
            json.dumps(data, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode()
        if self.journal_bytes + len(line) > self.limits.journal_bytes:
            self.issues["journal_byte_cap"] += 1
            return False
        # Charge even if an I/O error leaves an incomplete tail.
        self.journal_bytes += len(line)
        try:
            with (self.root / name).open("ab") as stream:
                stream.write(line)
        except OSError:
            self.issues["journal_write_failed"] += 1
            return False
        return True

    def detail_due(self, clock):
        return self.details and (
            self.next_sample_us is None
            or clock.simulation_time_us + 1 >= self.next_sample_us
        )

    def stage(self, clock, observation_id, entry, sensor_time_us):
        if not (
            self.detail_due(clock) or self.full_reference and not self.reference_capped
        ):
            return
        if entry is None:
            self.pending = clock, "missing_consumed_camera"
            return
        frame, image = entry
        if (
            sensor_time_us is None
            or frame != clock.world_frame
            or abs(sensor_time_us - clock.simulation_time_us) > 1
        ):
            self.pending = clock, "camera_frame_timestamp_mismatch"
            return
        try:
            payload, elapsed_us = jpeg(image)
        except Exception:
            self.pending = clock, "jpeg_encoding_failed"
            return
        if not 0 < len(payload) <= self.limits.frame_bytes:
            self.pending = clock, "jpeg_frame_byte_cap"
            return
        self.pending = (
            clock,
            (
                payload,
                {
                    "observation_id": observation_id,
                    "sensor_tag": SENSOR,
                    "sensor_frame": frame,
                    "sensor_time_us": sensor_time_us,
                    "sensor_source": "CARLA native callback matched to Agent-consumed BGRA",
                    "jpeg_encode_us": elapsed_us,
                },
            ),
        )

    def applied(self, clock, row):
        if self.apply_frame != clock.world_frame:
            self.apply_frame, self.apply_count = clock.world_frame, 0
        self.apply_count += 1
        self.apply_row = {
            field: row[field]
            for field in (
                "control_id",
                "prediction_id",
                "prediction_age_us",
                "prediction_fresh",
                "prediction_age_missing_reason",
                "reference",
                "reference_missing_reason",
                "applied",
                "generated_simulation_time_us",
                "generated_route_time_us",
                "generated_monotonic_time_ns",
                "generated_time_missing_reason",
                "applied_simulation_time_us",
                "applied_route_time_us",
                "applied_monotonic_time_ns",
                "applied_provenance",
            )
        }

    def drop(self, clock, reason, detail, reference):
        self.issues[reason] += 1
        self.counts["clip_sample_drops"] += int(detail)
        self.counts["reference_sample_drops"] += int(reference)
        if reference:
            self.reference_issues.add(reason)
        self.append(
            "drops.jsonl",
            {
                **asdict(clock),
                "reason": reason,
                "clip_sample": detail,
                "reference_sample": reference,
            },
        )

    def tick(self, clock):
        if self.last_tick is not None:
            if clock.world_frame == self.last_tick.world_frame:
                if (
                    clock.simulation_time_us != self.last_tick.simulation_time_us
                    or clock.route_time_us != self.last_tick.route_time_us
                ):
                    self.drop(
                        clock,
                        "clock_changed_for_world_frame",
                        self.details,
                        self.full_reference,
                    )
                return
            if any(
                getattr(clock, key) <= getattr(self.last_tick, key)
                for key in (
                    "world_frame",
                    "simulation_time_us",
                    "route_time_us",
                )
            ):
                self.drop(
                    clock, "world_clock_reversed", self.details, self.full_reference
                )
                return
            if clock.world_frame - self.last_tick.world_frame > 1:
                self.counts["skipped_world_frames"] += (
                    clock.world_frame - self.last_tick.world_frame - 1
                )
                self.drop(clock, "world_frame_gap", self.details, self.full_reference)
        self.last_tick = clock
        self.counts["world_ticks"] += 1
        detail = self.detail_due(clock)
        if detail:
            target = (
                self.next_sample_us
                if self.next_sample_us is not None
                else clock.simulation_time_us
            )
            slots = (
                clock.simulation_time_us + 1 - target
            ) // self.policy.sample_period_us
            self.next_sample_us = target + (slots + 1) * self.policy.sample_period_us
            self.counts["clip_samples_due"] += slots + 1
            if slots:
                self.counts["clip_samples_skipped"] += slots
                self.drop(clock, "clip_schedule_gap", True, False)
        reference = self.full_reference and not self.reference_capped
        pending, self.pending = self.pending, None
        if not (detail or reference):
            return
        if pending is None or pending[0].world_frame != clock.world_frame:
            self.drop(clock, "missing_sampled_world_frame", detail, reference)
            return
        if (
            pending[0].simulation_time_us != clock.simulation_time_us
            or pending[0].route_time_us != clock.route_time_us
        ):
            self.drop(clock, "sampled_world_clock_changed", detail, reference)
            return
        if isinstance(pending[1], str):
            self.drop(clock, pending[1], detail, reference)
            return
        payload, capture = pending[1]
        capture["applied_control"], capture["applied_control_missing_reason"] = (
            self.applied_for(clock)
        )
        if capture["applied_control"] is None:
            self.issues["same_frame_applied_control_unknown"] += 1
            if reference:
                self.reference_issues.add("same_frame_applied_control_unknown")
        frame = Frame(
            clock.world_frame,
            clock.simulation_time_us,
            clock.route_time_us,
            payload,
            capture,
        )
        if detail:
            if self.buffer.capture(frame):
                self.counts["clip_samples_retained"] += 1
            else:
                self.drop(clock, "clip_sample_not_retained", True, False)
        if reference:
            self.save_reference(frame)

    def applied_for(self, clock):
        if self.apply_frame != clock.world_frame:
            return None, "no successful Ego apply_control in this frame"
        if self.apply_count != 1:
            return None, "multiple successful Ego apply_control calls"
        if (
            self.apply_row["applied_simulation_time_us"] != clock.simulation_time_us
            or self.apply_row["applied_route_time_us"] != clock.route_time_us
        ):
            return None, "apply_control clock differs from the sampled world clock"
        return self.apply_row, None

    def save_reference(self, frame):
        size = len(frame.payload)
        if (
            len(self.reference_frames) >= self.limits.reference_frames
            or self.reference_bytes + size > self.limits.reference_jpeg_bytes
        ):
            self.cap_reference()
            return
        path = f"{frame.world_frame}.jpg"
        destination = self.root / "reference-jpeg" / path
        pending = destination.with_suffix(".jpg.partial")
        self.reference_bytes += size
        try:
            with pending.open("xb") as stream:
                stream.write(frame.payload)
            pending.replace(destination)
        except OSError:
            self.issues["reference_jpeg_write_failed"] += 1
            self.reference_issues.add("reference_jpeg_write_failed")
            return
        row = {
            "world_frame": frame.world_frame,
            "simulation_time_us": frame.simulation_time_us,
            "route_time_us": frame.route_time_us,
            "capture": frame.metadata,
            "bytes": size,
            "sha256": hashlib.sha256(frame.payload).hexdigest(),
            "path": path,
        }
        self.reference_frames.append(row)
        if not self.append("reference-jpeg.jsonl", row):
            self.reference_issues.add("reference_jpeg_index_partial")
        if (
            len(self.reference_frames) == self.limits.reference_frames
            or self.reference_bytes == self.limits.reference_jpeg_bytes
        ):
            self.cap_reference()

    def cap_reference(self):
        self.reference_capped = True
        self.issues["reference_cap"] += 1
        self.reference_issues.add("reference_cap")

    def signal(self, row):
        row = {**row, "source": self.signal_context}
        phase, actor = row["phase"], row["actor_id"]
        onset = None
        if row["level"] == "B":
            stamp = signal_clock(row)
            if phase == "candidate":
                if stamp is None or stamp[-1] != row.get("onset_route_time_us"):
                    self.issues["candidate_onset_clock_unverified"] += 1
                elif len(self.candidate_signals) > RISK_POLICY.actor_limit:
                    # TriggerCandidates may emit one extra candidate and immediately end it.
                    self.issues["candidate_witness_budget"] += 1
                elif self.append("signals.jsonl", row):
                    self.candidate_signals[actor] = row
                return
            candidate = self.candidate_signals.get(actor)
            if candidate is None or candidate["event_id"] != row["event_id"]:
                self.issues["candidate_onset_witness_unavailable"] += 1
                return
            if phase == "ended":
                del self.candidate_signals[actor]
            if phase == "detected":
                onset = candidate_pre_anchor(candidate, row)
                if onset is None:
                    self.issues["candidate_onset_clock_unverified"] += 1
                    return
            elif stamp is None:
                self.issues["candidate_onset_clock_unverified"] += 1
                return
        written = self.append("signals.jsonl", row)
        if phase != "detected" or (row["level"] == "B" and not written):
            return
        # Raw official IDs can contain slashes. Use a separate safe clip filename key.
        clip_id = hashlib.sha256(row["event_id"].encode()).hexdigest()
        self.buffer.request(
            clip_id, actor, row["route_time_us"], signal=row, pre_anchor_us=onset
        )
        if self.tier_events is not None:
            self.tier_events(clip_id, row)

    def official(self, clock, event_id, actor_id, event_type, source):
        if not self.details:
            return
        self.signal_context = {
            "kind": "bench2drive_traffic_event",
            **asdict(clock),
            **source,
        }
        self.triggers.official(
            event_id, actor_id, clock.route_time_us, event_type=event_type
        )

    def risks(self, clock, samples):
        if not self.details:
            return
        applicability = {True: "applicable", False: "inapplicable", None: "unresolved"}
        for actor_id in sorted(samples.keys() | self.triggers.actors.keys()):
            args, context = samples.get(
                actor_id,
                (
                    {"gap_m": None, "closing_mps": None, "applicable": None},
                    {
                        "missing_reason": "active scenario actor or snapshot not observed"
                    },
                ),
            )
            self.counts[f"risk_samples_{applicability[args['applicable']]}"] += 1
            if invalid_input := context.get("invalid_ttc_input"):
                self.counts[f"risk_samples_invalid_{invalid_input}"] += 1
            self.signal_context = {
                "kind": "carla_active_scenario_snapshot",
                **asdict(clock),
                **context,
                **args,
            }
            state = self.triggers.actors.get(actor_id)
            if state is None or clock.route_time_us > state.last_us:
                self.triggers.sample(actor_id, clock.route_time_us, **args)

    def progress(self):
        if self.details and self.last_tick is not None:
            self.buffer.finalize(self.last_tick.route_time_us)

    def stage_clip(self, row):
        entry = {
            **row,
            "clip_id": row["event_id"],
            "event_id": row["signal"]["event_id"],
        }
        if not self.append("clip-jpeg.jsonl", entry):
            self.issues["clip_metadata_partial"] += 1

    def render(self, name, directory, frames, hz, budget):
        try:
            return (
                *mux_frames(
                    self.root / name,
                    self.root / directory,
                    frames,
                    nominal_hz=hz,
                    byte_limit=budget,
                ),
                None,
            )
        except Exception as error:
            reason = (
                "video_byte_cap"
                if isinstance(error, VideoByteCap)
                else f"video_mux_or_verify_failed:{type(error).__name__}"
            )
            self.issues[reason] += 1
            return None, (), reason

    def render_clips(self):
        index = self.root / "clip-jpeg.jsonl"
        if not index.is_file():
            return
        with index.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                frames = row.pop("frames")
                issues = set(row["partial_reasons"])
                video, mapping = None, ()
                if frames:
                    video, mapping, failure = self.render(
                        row["clip_id"] + ".mkv",
                        "clip-jpeg",
                        frames,
                        1_000_000 // self.policy.sample_period_us,
                        self.limits.clip_video_bytes - self.clip_video_bytes,
                    )
                    if video:
                        self.clip_video_bytes += video["bytes"]
                    if failure:
                        issues.add(failure)
                    if any(
                        frame["capture"]["applied_control"] is None for frame in frames
                    ):
                        issues.add("same_frame_applied_control_unknown")
                if issues:
                    self.counts["partial_clips"] += 1
                self.append(
                    "clips.jsonl",
                    {
                        **row,
                        "state": "partial" if issues else "complete",
                        "partial_reasons": sorted(issues),
                        "video": video,
                        "captured_frames": len(frames),
                        "pts": mapping,
                        "jpeg_index": "clip-jpeg.jsonl",
                    },
                )

    def finish(self, evaluator_completed):
        if self.finished:
            return
        self.finished = True
        if self.details and self.last_tick:
            try:
                self.signal_context = {
                    "kind": "route_observation_ended",
                    **asdict(self.last_tick),
                }
                self.triggers.flush(self.last_tick.route_time_us)
                self.buffer.finalize(self.last_tick.route_time_us, flush=True)
                self.render_clips()
            except Exception as error:
                self.issues[f"clip_flush:{type(error).__name__}"] += 1
        if self.full_reference:
            try:
                self.finish_reference(evaluator_completed)
            except Exception as error:
                self.issues[f"reference_flush:{type(error).__name__}"] += 1
        state = (
            "complete"
            if (
                evaluator_completed
                and self.last_tick is not None
                and not self.issues
                and not self.counts["partial_clips"]
            )
            else "partial"
        )
        self.status(state, evaluator_completed)

    def finish_reference(self, evaluator_completed):
        issues = self.reference_issues
        if not evaluator_completed:
            issues.add("evaluator_ended_without_terminal_scenario")
        frames = self.reference_frames
        video, mapping = None, ()
        if frames:
            video, mapping, failure = self.render(
                "reference.mkv",
                "reference-jpeg",
                frames,
                20,
                self.limits.reference_video_bytes,
            )
            if failure:
                issues.add(failure)
            for row in mapping:
                if not self.append("reference-pts.jsonl", row):
                    issues.add("reference_pts_index_partial")
                    break
        else:
            issues.add("no_captured_frames")
        if issues:
            self.issues["reference_partial"] += 1
        self.write_json(
            "reference.json",
            {
                "state": "partial" if issues else "complete",
                "partial_reasons": sorted(issues),
                "captured_frames": len(frames),
                "actual_first": frames[0] if frames else None,
                "actual_last": frames[-1] if frames else None,
                "frames_due": self.counts["world_ticks"]
                + self.counts["skipped_world_frames"],
                "jpeg_bytes": self.reference_bytes,
                "jpeg_index": "reference-jpeg.jsonl",
                "pts_index": "reference-pts.jsonl" if mapping else None,
                "video": video,
            },
        )


def longitudinal_risk(snapshot, road_map, ego, actor):
    """Use only observed active same-lane vehicle interactions for longitudinal TTC."""

    def unresolved(reason, applicable=None):
        return {"gap_m": None, "closing_mps": None, "applicable": applicable}, {
            "missing_reason": reason,
            "source": "CARLA actor snapshots and Map.get_waypoint(project_to_road=False)",
        }

    def invalid(field):
        args, context = unresolved(
            f"invalid {field.replace('_', ' ')} for longitudinal TTC"
        )
        return args, {**context, "invalid_ttc_input": field}

    def xyz(vector):
        return vector.x, vector.y, vector.z

    def finite_vector(vector):
        return all(map(isfinite, xyz(vector)))

    if not actor.type_id.startswith("vehicle."):
        return unresolved("nonvehicle cross-path context is unresolved")
    host, target = snapshot.find(ego.id), snapshot.find(actor.id)
    if host is None or target is None:
        return unresolved("actor state missing in current snapshot")
    host_pose, target_pose = host.get_transform(), target.get_transform()
    if not all(finite_vector(pose.location) for pose in (host_pose, target_pose)):
        return invalid("snapshot_position")
    host_lane, target_lane = (
        road_map.get_waypoint(transform.location, project_to_road=False)
        for transform in (host_pose, target_pose)
    )
    if (
        host_lane is None
        or target_lane is None
        or host_lane.is_junction
        or target_lane.is_junction
    ):
        return unresolved("exact nonjunction lane overlap is unavailable")

    def lane_key(lane):
        return lane.road_id, lane.section_id, lane.lane_id

    if any(str(lane.lane_type) != "Driving" for lane in (host_lane, target_lane)):
        return unresolved("shared driving-lane context is unavailable")
    if lane_key(host_lane) != lane_key(target_lane):
        return unresolved("vehicles do not occupy the same driving lane", False)
    if not all(
        isfinite(angle)
        for pose in (host_pose, target_pose)
        for angle in (pose.rotation.pitch, pose.rotation.yaw, pose.rotation.roll)
    ):
        return invalid("snapshot_rotation")
    forward, right = host_pose.get_forward_vector(), host_pose.get_right_vector()
    target_forward, target_right = (
        target_pose.get_forward_vector(),
        target_pose.get_right_vector(),
    )
    if not all(
        finite_vector(axis) and any(xyz(axis))
        for axis in (forward, right, target_forward, target_right)
    ):
        return invalid("heading_vector")

    def projection(vector, axis):
        return vector.x * axis.x + vector.y * axis.y

    heading_alignment = projection(target_forward, forward)
    if not isfinite(heading_alignment):
        return invalid("heading_projection")
    if heading_alignment < 0.9:
        return unresolved("target heading is unresolved for longitudinal TTC")

    def box_center(transform, location):
        return transform.transform(
            type(location)(x=location.x, y=location.y, z=location.z)
        )

    host_box, target_box = ego.bounding_box, actor.bounding_box
    if not all(finite_vector(box.location) for box in (host_box, target_box)):
        return invalid("bounding_box_center")
    host_extent, target_extent = host_box.extent, target_box.extent
    if not all(
        isfinite(value) and value > 0
        for extent in (host_extent, target_extent)
        for value in xyz(extent)
    ):
        return invalid("bounding_box_extent")
    host_center = box_center(host_pose, host_box.location)
    target_center = box_center(target_pose, target_box.location)
    if not all(finite_vector(center) for center in (host_center, target_center)):
        return invalid("transformed_bounding_box_center")
    separation = target_center - host_center
    ahead = projection(separation, forward)
    lateral = abs(projection(separation, right))
    max_lateral = host_extent.y + target_extent.y
    max_vertical = host_extent.z + target_extent.z
    if not all(
        map(isfinite, (ahead, lateral, separation.z, max_lateral, max_vertical))
    ):
        return invalid("footprint_projection")
    if ahead <= 0 or lateral > max_lateral or abs(separation.z) > max_vertical:
        return unresolved("target footprint does not overlap forward travel", False)
    host_velocity, target_velocity = host.get_velocity(), target.get_velocity()
    if not all(
        finite_vector(velocity) for velocity in (host_velocity, target_velocity)
    ):
        return invalid("snapshot_velocity")
    host_speed = projection(host_velocity, forward)
    target_speed = projection(target_velocity, forward)
    closing = host_speed - target_speed
    if not all(map(isfinite, (host_speed, target_speed, closing))):
        return invalid("longitudinal_velocity")
    if host_speed <= 0.5 or closing <= 0:
        return unresolved("ego stationary or target not closing", False)
    target_half_length = (
        abs(heading_alignment) * target_extent.x
        + abs(projection(target_right, forward)) * target_extent.y
    )
    gap = ahead - host_extent.x - target_half_length
    if not isfinite(gap):
        return invalid("longitudinal_clearance")
    if gap <= 0:
        return unresolved("observed box overlap has no positive TTC clearance")
    if not isfinite(gap / closing):
        return invalid("longitudinal_ttc")
    return {"gap_m": gap, "closing_mps": closing, "applicable": True}, {
        "lane": lane_key(host_lane),
        "lateral_center_separation_m": lateral,
        "heading_alignment": heading_alignment,
        "ego_longitudinal_speed_mps": host_speed,
        "actor_longitudinal_speed_mps": target_speed,
        "ego_center_world_m": [host_center.x, host_center.y, host_center.z],
        "actor_center_world_m": [target_center.x, target_center.y, target_center.z],
        "coordinate_frame": "carla_world",
        "source": "CARLA actor snapshots, bounding boxes, and exact common driving lane",
    }
