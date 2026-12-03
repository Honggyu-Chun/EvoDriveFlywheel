"""Bounded evidence and trigger candidates for replay and live observation."""

from collections import deque
from dataclasses import asdict, dataclass, field
from fractions import Fraction
import hashlib
import math
import re


@dataclass(frozen=True)
class CapturePolicy:
    pre_us: int = 10_000_000
    post_us: int = 5_000_000
    sample_period_us: int = 250_000
    ram_bytes: int = 24 * 1024 * 1024
    disk_bytes: int = 64 * 1024 * 1024
    ring_frames: int = 41
    queue_frames: int = 64
    clips: int = 8
    candidates: int = 1024

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in asdict(self).values()):
            raise ValueError("Evidence bounds must be positive integers")


@dataclass(frozen=True)
class Frame:
    world_frame: int
    simulation_time_us: int
    route_time_us: int
    payload: bytes
    metadata: dict | None = None


@dataclass
class Clip:
    event_id: str
    actor_id: int | None
    start_us: int
    end_us: int
    signal: dict | None = None
    frames: list = field(default_factory=list)
    issues: set = field(default_factory=set)


class EvidenceBuffer:
    """Retain one sampled pre-window and bounded writes for independent event clips."""

    def __init__(self, root, policy, emit, *, pre_extension_us=0):
        if type(pre_extension_us) is not int or pre_extension_us < 0:
            raise ValueError("Evidence pre-history extension must be nonnegative")
        self.root, self.policy, self.emit = root, policy, emit
        self.pre_extension_us = pre_extension_us
        root.mkdir()
        self.ring = deque()
        self.queue = deque()
        self.clips = {}
        self.seen = {}
        self.ring_bytes = 0
        self.queue_bytes = 0
        self.disk_bytes = 0
        self.last = None
        self.last_sample_us = None
        self.peak_ring_frames = self.peak_queue_frames = self.peak_payload_bytes = 0

    def update_peaks(self):
        self.peak_ring_frames = max(self.peak_ring_frames, len(self.ring))
        self.peak_queue_frames = max(self.peak_queue_frames, len(self.queue))
        self.peak_payload_bytes = max(
            self.peak_payload_bytes, self.retained_payload_bytes
        )

    @property
    def retained_payload_bytes(self):
        # Count queued references separately even when they share the same immutable bytes.
        return self.ring_bytes + self.queue_bytes

    def trim(self, now, incoming=0):
        while self.ring and (
            self.ring[0].route_time_us
            < now - self.policy.pre_us - self.pre_extension_us
            or (incoming and len(self.ring) >= self.policy.ring_frames)
            or self.retained_payload_bytes + incoming > self.policy.ram_bytes
        ):
            self.ring_bytes -= len(self.ring.popleft().payload)

    def capture(self, frame):
        if not isinstance(frame.payload, bytes) or not frame.payload:
            raise ValueError("Expected a nonempty encoded frame")
        stamp = (frame.world_frame, frame.simulation_time_us, frame.route_time_us)
        if any(type(v) is not int or v < 0 for v in stamp):
            raise ValueError("Invalid capture frame clock")
        if self.last is not None and any(
            now <= last for now, last in zip(stamp, self.last)
        ):
            raise ValueError("Capture clocks must increase")
        self.last = stamp
        self.trim(frame.route_time_us)
        if (
            self.last_sample_us is not None
            and frame.route_time_us + 1
            < self.last_sample_us + self.policy.sample_period_us
        ):
            return False
        self.last_sample_us = frame.route_time_us
        self.trim(frame.route_time_us, len(frame.payload))
        inside = [
            clip
            for clip in self.clips.values()
            if clip.start_us <= frame.route_time_us < clip.end_us
        ]
        if self.retained_payload_bytes + len(frame.payload) > self.policy.ram_bytes:
            for clip in inside:
                clip.issues.add("ram_budget")
            return False
        self.ring.append(frame)
        self.ring_bytes += len(frame.payload)
        self.update_peaks()
        for clip in inside:
            self.enqueue(clip, frame)
        return True

    def enqueue(self, clip, frame):
        if len(self.queue) >= self.policy.queue_frames:
            clip.issues.add("queue_budget")
        elif self.retained_payload_bytes + len(frame.payload) > self.policy.ram_bytes:
            clip.issues.add("ram_budget")
        else:
            self.queue.append((clip, frame))
            self.queue_bytes += len(frame.payload)
            self.update_peaks()

    def request(
        self,
        event_id,
        actor_id,
        detected_route_time_us,
        *,
        signal=None,
        pre_anchor_us=None,
    ):
        if (
            not re.fullmatch(r"[A-Za-z0-9_:-]{1,128}", event_id)
            or type(detected_route_time_us) is not int
            or detected_route_time_us < 0
        ):
            raise ValueError("Invalid evidence request identity or clock")
        anchor = detected_route_time_us if pre_anchor_us is None else pre_anchor_us
        if (
            type(anchor) is not int
            or anchor < 0
            or not 0 <= detected_route_time_us - anchor <= self.pre_extension_us
        ):
            raise ValueError(
                "Evidence request pre-anchor is outside the bounded history"
            )
        identity = (actor_id, detected_route_time_us, anchor)
        if event_id in self.seen:
            if self.seen[event_id] != identity:
                raise ValueError(
                    "Evidence event ID belongs to another actor, detection time or pre-anchor"
                )
            return
        clip = Clip(
            event_id,
            actor_id,
            anchor - self.policy.pre_us,
            detected_route_time_us + self.policy.post_us,
            signal,
        )
        if len(self.seen) >= self.policy.candidates:
            clip.issues.add("candidate_budget")
        else:
            self.seen[event_id] = identity
            if len(self.clips) >= self.policy.clips:
                clip.issues.add("active_clip_budget")
        if clip.issues:
            self.publish(clip)
            return
        self.clips[event_id] = clip
        for frame in self.ring:
            if clip.start_us <= frame.route_time_us < clip.end_us:
                self.enqueue(clip, frame)

    def drain(self):
        while self.queue:
            clip, frame = self.queue.popleft()
            size = len(frame.payload)
            self.queue_bytes -= size
            if self.disk_bytes + size > self.policy.disk_bytes:
                clip.issues.add("disk_budget")
                continue
            path = self.root / f"{clip.event_id}-{frame.world_frame}.frame"
            pending = path.with_suffix(".partial")
            try:
                with pending.open("xb") as stream:
                    stream.write(frame.payload)
                pending.replace(path)
            except OSError:
                clip.issues.add("writer_error")
                try:
                    pending.unlink(missing_ok=True)
                except OSError:
                    # Charge an unknown partial write conservatively against the remaining budget.
                    self.disk_bytes += size
                continue
            self.disk_bytes += size
            clip.frames.append(
                {
                    "world_frame": frame.world_frame,
                    "simulation_time_us": frame.simulation_time_us,
                    "route_time_us": frame.route_time_us,
                    "path": path.name,
                    "bytes": size,
                    "sha256": hashlib.sha256(frame.payload).hexdigest(),
                    **(
                        {"capture": frame.metadata}
                        if frame.metadata is not None
                        else {}
                    ),
                }
            )

    def finalize(self, route_time_us, *, flush=False):
        self.drain()
        for event_id, clip in list(self.clips.items()):
            if not flush and route_time_us < clip.end_us:
                continue
            if route_time_us < clip.end_us:
                clip.issues.add("route_ended_before_post_window")
            self.publish(clip)
            del self.clips[event_id]

    def publish(self, clip):
        times = [frame["route_time_us"] for frame in clip.frames]
        step = self.policy.sample_period_us
        if not times:
            clip.issues.add("no_captured_frames")
        else:
            if times[0] - clip.start_us >= step:
                clip.issues.add("pre_window_incomplete")
            if clip.end_us - times[-1] > step:
                clip.issues.add("post_window_incomplete")
            if any(b - a > step + 1 for a, b in zip(times, times[1:])):
                clip.issues.add("sampling_gap")
        self.emit(
            {
                "event_id": clip.event_id,
                "actor_id": clip.actor_id,
                "state": "partial" if clip.issues else "complete",
                "requested_start_route_time_us": clip.start_us,
                "requested_end_route_time_us_exclusive": clip.end_us,
                "actual_first_route_time_us": times[0] if times else None,
                "actual_last_route_time_us": times[-1] if times else None,
                "partial_reasons": sorted(clip.issues),
                "frames": clip.frames,
                **({"signal": clip.signal} if clip.signal is not None else {}),
            }
        )


def pts_timeline(frames, pts, time_base, *, sample_period_us):
    """Pair every verified encoded-frame PTS with the actual source frame clock."""
    rate = Fraction(time_base)
    if rate <= 0 or sample_period_us <= 0 or len(pts) != len(frames) or not pts:
        raise ValueError("Expected a nonempty one-to-one video timeline")
    if any(type(t) is not int for t in pts):
        raise ValueError("PTS must be exact integer ticks")
    if any(
        Fraction(b - a) * rate != Fraction(sample_period_us, 1_000_000)
        for a, b in zip(pts, pts[1:])
    ):
        raise ValueError("Encoded output does not have the declared cadence")
    axes = ("world_frame", "simulation_time_us", "route_time_us")
    if any(b[axis] <= a[axis] for a, b in zip(frames, frames[1:]) for axis in axes):
        raise ValueError("Source frame clock is duplicated or reversed")
    return [
        {
            "pts": stamp,
            "pts_time_base": str(rate),
            **{axis: frame[axis] for axis in axes},
        }
        for stamp, frame in zip(pts, frames)
    ]


def ttc_seconds(gap_m, closing_mps, *, applicable):
    """Only use longitudinal TTC when the upstream interaction check applies."""
    if applicable is not True or any(
        type(v) not in (int, float) or not math.isfinite(v)
        for v in (gap_m, closing_mps)
    ):
        return None
    return gap_m / closing_mps if gap_m > 0 and closing_mps > 0 else None


def retrospective_pet(first_exit_us, second_entry_us, *, as_of_us):
    if any(
        type(v) is not int or v < 0 for v in (first_exit_us, second_entry_us, as_of_us)
    ):
        return {"pet_us": None, "reason": "passage clocks missing"}
    if max(first_exit_us, second_entry_us) > as_of_us:
        return {"pet_us": None, "reason": "both passages must already be observed"}
    if second_entry_us < first_exit_us:
        return {"pet_us": None, "reason": "occupancies overlap"}
    return {
        "pet_us": second_entry_us - first_exit_us,
        "reason": None,
        "retrospective": True,
    }


@dataclass(frozen=True)
class TriggerPolicy:
    enter_ttc_s: float
    leave_ttc_s: float
    persist_us: int
    recovery_us: int
    max_gap_us: int
    actor_limit: int = 128
    official_limit: int = 1024

    def __post_init__(self):
        if not math.isfinite(self.enter_ttc_s) or not math.isfinite(self.leave_ttc_s):
            raise ValueError("Expected finite TTC bounds")
        if not 0 < self.enter_ttc_s < self.leave_ttc_s or any(
            type(v) is not int or v <= 0
            for v in (
                self.persist_us,
                self.recovery_us,
                self.max_gap_us,
                self.actor_limit,
                self.official_limit,
            )
        ):
            raise ValueError("Invalid candidate bounds")


RISK_POLICY = TriggerPolicy(2.0, 3.0, 300_000, 500_000, 250_000)
FRONT_CANDIDATE_WINDOW = "phase6-front-candidate-window/v1"
CANDIDATE_PRE_EXTENSION_US = RISK_POLICY.persist_us + RISK_POLICY.max_gap_us
SIGNAL_CLOCK = ("world_frame", "simulation_time_us", "route_time_us")


def signal_clock(row):
    source = row.get("source")
    if not isinstance(source, dict):
        return None
    stamp = tuple(source.get(key) for key in SIGNAL_CLOCK)
    if (
        all(type(value) is int and value >= 0 for value in stamp)
        and type(row.get("route_time_us")) is int
        and stamp[-1] == row.get("route_time_us")
    ):
        return stamp
    return None


def candidate_pre_anchor(candidate, detection):
    """Use only the matching observed candidate and a strictly later detection."""
    if (
        candidate is None
        or candidate.get("level") != "B"
        or candidate.get("phase") != "candidate"
        or detection.get("level") != "B"
        or detection.get("phase") != "detected"
        or type(candidate.get("actor_id")) is not int
        or type(detection.get("actor_id")) is not int
        or candidate["actor_id"] != detection.get("actor_id")
        or candidate.get("event_id") != detection.get("event_id")
    ):
        return None
    onset, detected = signal_clock(candidate), signal_clock(detection)
    if (
        onset is not None
        and detected is not None
        and candidate["source"].get("kind") == "carla_active_scenario_snapshot"
        and detection["source"].get("kind") == "carla_active_scenario_snapshot"
        and all(start < stop for start, stop in zip(onset, detected, strict=True))
        and onset[-1]
        == candidate.get("onset_route_time_us")
        == detection.get("onset_route_time_us")
        and RISK_POLICY.persist_us
        <= detected[-1] - onset[-1]
        <= CANDIDATE_PRE_EXTENSION_US
    ):
        return onset[-1]
    return None


@dataclass
class ActorCandidate:
    identifier: str
    onset_us: int
    last_us: int
    detected: bool = False
    recovery_start_us: int | None = None


class TriggerCandidates:
    """Independent actor histories plus immediate authoritative Event references."""

    def __init__(self, policy, emit):
        self.policy, self.emit = policy, emit
        self.actors = {}
        self.official_ids = {}

    def row(self, actor, state, phase, time_us, **fields):
        self.emit(
            {
                "level": "B",
                "event_id": state.identifier,
                "actor_id": actor,
                "onset_route_time_us": state.onset_us,
                "phase": phase,
                "route_time_us": time_us,
                **fields,
            }
        )

    def sample(self, actor, time_us, *, gap_m, closing_mps, applicable):
        if (
            type(actor) is not int
            or actor < 0
            or type(time_us) is not int
            or time_us < 0
        ):
            raise ValueError("Candidate requires a known actor and route time")
        state = self.actors.get(actor)
        score = ttc_seconds(gap_m, closing_mps, applicable=applicable)
        if state is not None:
            if time_us <= state.last_us:
                raise ValueError("Actor sample clock is duplicated or reversed")
            if time_us - state.last_us > self.policy.max_gap_us or score is None:
                self.row(
                    actor,
                    state,
                    "ended",
                    time_us,
                    reason="evidence_gap_or_inapplicable",
                )
                del self.actors[actor]
                state = None
        if state is None:
            if score is None or score >= self.policy.enter_ttc_s:
                return
            state = ActorCandidate(f"candidate:{actor}:{time_us}", time_us, time_us)
            self.row(actor, state, "candidate", time_us, ttc_s=score)
            if len(self.actors) >= self.policy.actor_limit:
                self.row(actor, state, "ended", time_us, reason="actor_state_budget")
                return
            self.actors[actor] = state
            return
        state.last_us = time_us
        if not state.detected:
            if score >= self.policy.enter_ttc_s:
                self.row(actor, state, "ended", time_us, reason="persistence_not_met")
                del self.actors[actor]
            elif time_us - state.onset_us >= self.policy.persist_us:
                state.detected = True
                self.row(actor, state, "detected", time_us, ttc_s=score)
        elif score >= self.policy.leave_ttc_s:
            if state.recovery_start_us is None:
                state.recovery_start_us = time_us
                self.row(actor, state, "recovery_candidate", time_us, ttc_s=score)
            elif time_us - state.recovery_start_us >= self.policy.recovery_us:
                self.row(actor, state, "ended", time_us, reason="recovery_confirmed")
                del self.actors[actor]
        else:
            state.recovery_start_us = None

    def official(self, event_id, actor, time_us, *, event_type):
        immediate = {
            "COLLISION_STATIC",
            "COLLISION_VEHICLE",
            "COLLISION_PEDESTRIAN",
            "TRAFFIC_LIGHT_INFRACTION",
            "STOP_INFRACTION",
            "OUTSIDE_ROUTE_LANES_INFRACTION",
            "SCENARIO_TIMEOUT",
            "ROUTE_TIMEOUT",
            "YIELD_TO_EMERGENCY_VEHICLE",
            "VEHICLE_BLOCKED",
            "ROUTE_DEVIATION",
        }
        if event_type not in immediate:
            return
        if event_id in self.official_ids:
            if self.official_ids[event_id] != (actor, event_type):
                raise ValueError("Conflicting official event identity")
            return
        indexed = len(self.official_ids) < self.policy.official_limit
        if indexed:
            self.official_ids[event_id] = (actor, event_type)
        self.emit(
            {
                "level": "A",
                "phase": "detected",
                "event_id": event_id,
                "actor_id": actor,
                "event_type": event_type,
                "route_time_us": time_us,
                "dedup_indexed": indexed,
            }
        )

    def flush(self, time_us):
        for actor, state in self.actors.items():
            self.row(
                actor, state, "ended", time_us, reason="route_ended_before_resolution"
            )
        self.actors.clear()
