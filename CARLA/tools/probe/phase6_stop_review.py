"""Offline stop review from explicitly observed or synthetic movement evidence."""

from collections import deque
from dataclasses import asdict, dataclass

from phase6_records import Clock


SIGNAL_STATES = {"hold", "pass", "not_applicable", "unknown"}
MOTION_STATES = {"stopped", "moving", "unknown"}
CLOCK_FIELDS = ("world_frame", "simulation_time_us", "route_time_us")


@dataclass(frozen=True)
class StopSample:
    clock: Clock
    motion: str = "unknown"
    progress_expected: bool | None = None
    signal: str = "unknown"
    pedestrian: str = "unknown"
    path_clear: bool | None = None
    sources: dict | None = None

    def __post_init__(self):
        if (
            self.motion not in MOTION_STATES
            or self.signal not in SIGNAL_STATES
            or self.pedestrian not in SIGNAL_STATES
            or any(
                v is not None and type(v) is not bool
                for v in (self.progress_expected, self.path_clear)
            )
            or self.sources is not None
            and not isinstance(self.sources, dict)
        ):
            raise ValueError("Invalid observed motion or path disposition")

    def sourced(self, field, unknown):
        source = (self.sources or {}).get(field)
        return (
            getattr(self, field)
            if isinstance(source, str) and source.strip()
            else unknown
        )


def stop_disposition(sample):
    """Require evidence for the applicable rules, motion, and current path."""
    motion = sample.sourced("motion", "unknown")
    expected = sample.sourced("progress_expected", None)
    signal = sample.sourced("signal", "unknown")
    pedestrian = sample.sourced("pedestrian", "unknown")
    clear = sample.sourced("path_clear", None)
    if expected is False:
        return "not_applicable", "route_progress_not_expected"
    if motion == "moving":
        return "not_applicable", "ego_moving"
    if motion != "stopped" or expected is None:
        return "unknown", "ego_standstill_or_route_progress_unverified"
    if signal == "hold":
        return "justified_wait", "controlling_signal_requires_wait"
    if pedestrian == "hold":
        return "justified_wait", "pedestrian_conflict_requires_yield"
    if clear is False:
        return "justified_wait", "observed_path_unavailable"
    if signal == "unknown" or pedestrian == "unknown" or clear is None:
        return "unknown", "permission_or_path_clearance_unverified"
    return "permitted_stop", "route_progress_permitted_and_path_clear"


@dataclass
class Episode:
    identifier: str
    onset: Clock
    last_support: Clock
    detected: Clock | None = None


def times(clock):
    return tuple(getattr(clock, k) for k in CLOCK_FIELDS)


def official_clock(row, prefix):
    if any(
        type(row.get(prefix + key)) is not int or row[prefix + key] < 0
        for key in CLOCK_FIELDS
    ):
        return None
    return {key: row[prefix + key] for key in CLOCK_FIELDS}


class StopReview:
    """Bounded, per-Ego replay; this observer cannot set a driving or statistics outcome."""

    def __init__(self, actor_id, emit, *, sustain_us, max_gap_us, history_limit=64):
        if (
            type(actor_id) is not int
            or actor_id < 0
            or any(
                type(value) is not int or value <= 0
                for value in (sustain_us, max_gap_us, history_limit)
            )
        ):
            raise ValueError(
                "Stop review requires an observed actor and explicit bounds"
            )
        self.actor_id = actor_id
        self.emit = emit
        self.sustain_us, self.max_gap_us = sustain_us, max_gap_us
        self.current = self.last = None
        self.history = deque(maxlen=history_limit)
        self.finished = False

    def publish(self, episode, phase, clock, reason, sources=None):
        self.emit(
            {
                "kind": "offline_stop_review",
                "phase": phase,
                "candidate_id": episode.identifier,
                "actor_id": self.actor_id,
                "clock": asdict(clock),
                "onset": asdict(episode.onset),
                "detected": asdict(episode.detected),
                "last_supported": asdict(episode.last_support),
                "reason": reason,
                "sources": dict(sources or {}),
            }
        )

    def close(self, clock, reason):
        episode, self.current = self.current, None
        if episode is not None and episode.detected is not None:
            self.history.append(episode)
            self.publish(episode, "ended", clock, reason)

    def sample(self, sample):
        if self.finished:
            raise ValueError("Stop review is already finalized")
        clock = sample.clock
        if self.last is not None:
            if any(now <= prior for now, prior in zip(times(clock), times(self.last))):
                raise ValueError("Stop sample world or route clock did not increase")
            if clock.route_time_us - self.last.route_time_us > self.max_gap_us:
                self.close(clock, "observation_gap")
        self.last = clock
        disposition, reason = stop_disposition(sample)
        if disposition != "permitted_stop":
            self.close(clock, reason)
            return disposition, reason
        if self.current is None:
            self.current = Episode(
                f"stop-review:{self.actor_id}:{clock.world_frame}", clock, clock
            )
        episode = self.current
        episode.last_support = clock
        if (
            episode.detected is None
            and clock.route_time_us - episode.onset.route_time_us >= self.sustain_us
        ):
            episode.detected = clock
            self.publish(episode, "candidate", clock, reason, sample.sources)
        return disposition, reason

    def finish(self, clock):
        if self.finished:
            return
        if self.last is not None and any(
            end < prior for end, prior in zip(times(clock), times(self.last))
        ):
            raise ValueError("Stop review termination precedes observations")
        self.close(clock, "route_ended")
        self.finished = True

    def link_official(self, row):
        """Cross-reference a native VehicleBlocked event by its occurrence, not first sight."""
        occurred = official_clock(row, "occurred_")
        seen = official_clock(row, "first_seen_")
        result = {
            "state": "unknown",
            "candidate_id": None,
            "official_event_id": row.get("event_id"),
            "occurred": occurred,
            "first_seen": seen,
        }
        if row.get("event_type") != "VEHICLE_BLOCKED":
            return {
                **result,
                "state": "not_applicable",
                "reason": "different_official_event_type",
            }
        if row.get("criterion_subject_id") != self.actor_id:
            return {**result, "reason": "official_criterion_subject_not_confirmed"}
        if (
            not isinstance(result["official_event_id"], str)
            or not result["official_event_id"]
        ):
            return {**result, "reason": "native_official_identity_unavailable"}
        if (
            occurred is None
            or seen is None
            or any(occurred[k] > seen[k] for k in CLOCK_FIELDS)
        ):
            return {
                **result,
                "reason": "official_occurrence_or_first_seen_clock_unverified",
            }
        for candidate in (self.current, *reversed(self.history)):
            if candidate is None or candidate.detected is None:
                continue
            first, last = times(candidate.detected), times(candidate.last_support)
            if all(
                lower <= occurred[key] <= upper
                for key, lower, upper in zip(CLOCK_FIELDS, first, last)
            ):
                return {
                    **result,
                    "state": "linked",
                    "candidate_id": candidate.identifier,
                    "reason": None,
                }
        return {
            **result,
            "reason": "no_retained_confirmed_stop_covers_official_occurrence",
        }
