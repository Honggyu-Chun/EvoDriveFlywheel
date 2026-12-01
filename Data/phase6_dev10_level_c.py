"""Read separately attested Level C candidates against an admitted first Dev10 Attempt."""

import argparse
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path

from phase6_frozen_sim import DEV10_COMMIT
from phase6_ingest import INCOMING, digest_text, directory, integer, json_object, read_file, require
from phase6_level_c_technical import NULL_OUTCOMES, canonical_event_source, clocks, event_key, indexes, technical
from phase6_live import source_file, verified_artifact
from phase6_live_records import rows
from phase6_native_capture import DEV10_STORE, NativeCaptureStore
from phase6_sim_export_check import SCHEMA, STREAM_PATHS

JOURNAL = "level-c-observations.jsonl"
MAX_BYTES = 32 * 1024**2
MAX_ROWS = 8192
MAX_LINE = 1024**2


def attached_json(folder, name, expected):
    with directory(folder) as fd:
        raw = read_file(fd, name)
    require(sha256(raw).hexdigest() == digest_text(expected), f"separate Dev10 Level C {name} SHA mismatch")
    return json_object(raw)


@contextmanager
def checked_sidecar(folder, status):
    spec = status["journal"]
    require(isinstance(spec, dict) and spec["file"] == JOURNAL and integer(spec["bytes"])
            and spec["bytes"] <= MAX_BYTES, "missing or oversized Level C candidate journal")
    expected = digest_text(spec["sha256"])
    with directory(folder) as parent, source_file(parent, JOURNAL) as (source, info):
        require(info.st_size == spec["bytes"], "Dev10 Level C journal length mismatch")
        calculated = sha256()
        count = 0

        def stream():
            nonlocal count
            while raw := source.readline(MAX_LINE + 1):
                count += 1
                require(count <= MAX_ROWS and len(raw) <= MAX_LINE and raw.endswith(b"\n"),
                        "Dev10 Level C row limit or retained prefix mismatch")
                calculated.update(raw)
                yield json_object(raw)

        yield stream()
        require(calculated.hexdigest() == expected and count == status["accepted_rows"],
                "Dev10 Level C journal SHA or accepted row count mismatch")


def check_world(row, observed):
    require(row["snapshot_phase"] == "world_tick_snapshot_before_current_tree_update"
            and row["behavior_phase"] == "post_tick_observation", "unsupported Dev10 Level C sampling phases")
    anchor = clocks(row)
    require(all(map(integer, anchor.values())) and integer(row["ego_actor_id"]) and integer(row["monotonic_time_ns"]),
            "invalid Dev10 Level C world clock or Ego ID")
    if observed is not None:
        pose = observed.get("ego_pose") or {}
        speed = pose.get("snapshot_velocity") or {}
        snapshot = row["ego_snapshot"]["pose"]
        require(anchor == clocks(observed) and row["monotonic_time_ns"] >= observed["monotonic_time_ns"]
                and (speed.get("ego_actor_id") is None or speed["ego_actor_id"] == row["ego_actor_id"]),
                "Dev10 Level C world sample disagrees with sealed observation")
        if pose and snapshot:
            require(snapshot["frame"] == pose["frame"] == "carla_world"
                    and snapshot["origin_xyz_m"] == pose["actor_origin_xyz_m"]
                    and (not speed or snapshot["velocity_xyz_mps"] == speed["xyz_mps"]),
                    "Dev10 Level C Ego snapshot disagrees with sealed pose or velocity")
    candidates = []
    for item in row["scenarios"]:
        require(item.get("native_occurrence") is None and item.get("ego_exposed") is None
                and item.get("scenario_success") is None and item.get("scenario_failure") is None,
                "Dev10 Level C candidate cannot establish occurrence, exposure or outcome")
        if "instance_id" not in item:
            require(item.get("reason"), "Dev10 Level C missing instance lacks reason")
            continue
        require(item["ego_actor_id"] == row["ego_actor_id"], "Dev10 Level C scenario belongs to another Ego")
        if "actor_snapshot" in item:
            present = [item["actor_id"]] if item["actor_snapshot"]["pose"] is not None else []
        elif item.get("actor_inventory_reason") == "scenario_actor_inventory_capped":
            present = []
        else:
            present = [member["actor_id"] for member in item["actor_roster"] if member["snapshot"]["pose"] is not None]
        require(all(integer(actor) and actor != row["ego_actor_id"] for actor in present),
                "invalid Dev10 Level C scenario Actor")
        candidates.extend((item["scenario_id"], item["instance_id"], actor, row["ego_actor_id"]) for actor in present)
    return anchor, candidates


def check_link(link, raw, world):
    require(raw is not None and link["original"] == canonical_event_source(raw) and all(
        link[field] == raw.get(field) for field in ("event_id", "revision", "event_type", "criterion", "original_event_key", "native_event_id",
                                                   "actor_id", "criterion_subject_id")), "Dev10 Level C official Event revision or canonical SHA mismatch")
    require((link["occurred"], link["first_seen"], link["emitted_at"]) ==
            (clocks(raw, "occurred_"), clocks(raw, "first_seen_"), clocks(raw))
            and link["emitted_monotonic_time_ns"] == raw["monotonic_time_ns"],
            "Dev10 Level C occurrence or first-seen clock mismatch")
    if link["link_reason"] is not None:
        require(link["scenario_id"] is None and link["instance_id"] is None,
                "Dev10 Level C missing event link acquired an Instance")
        return False
    occurred = link["occurred"]
    anchor, candidates = world.get(occurred["world_frame"], (None, []))
    actors = (link["actor_id"], link["criterion_subject_id"])
    matches = [item[:2] for item in candidates if item[2:] == actors]
    require(anchor is not None and anchor == occurred and link["ego_actor_id"] == actors[1]
            and matches == [(link["scenario_id"], link["instance_id"])],
            "Dev10 Level C event has no unique same-frame Scenario and Actor reference")
    return True


def review_level_c(store, run, attempt, seal_sha, folder, status_sha, timing_sha=None):
    seal, receipt, bundle = store.read(run, attempt, digest_text(seal_sha))
    require(receipt["producer_commit"] == DEV10_COMMIT and receipt["evaluation_cohort"] == "dev10_first_capture",
            "Dev10 Level C candidates require the admitted official first Attempt")
    folder = Path(folder).absolute()
    require(folder.is_relative_to(INCOMING) and folder != INCOMING and not any(
        (parent / "manifest.json").exists() or (parent / "attempt.json").exists()
        for parent in (folder, *folder.parents) if parent.is_relative_to(INCOMING)),
        "Dev10 Level C candidate folder must be separate from the sealed Attempt")
    status = attached_json(folder, "status.json", status_sha)
    technical(status, seal.scope)
    state = status["state"]
    require(state in ("incomplete", "partial", "complete"), "invalid Dev10 Level C candidate status")
    result = {**seal.scope, "manifest_sha256": seal.digest, "source_kind": seal.meta["source_kind"], "state": state,
              "status_sha256": status_sha, "final_statistics_eligible": False, "expert_eligible": False, **NULL_OUTCOMES}
    if timing_sha is not None:
        timing = attached_json(folder, "capture-timing.json", timing_sha)
        technical(timing, seal.scope)
        require(integer(timing["timed_calls"]) and integer(timing["calls"]) and timing["timed_calls"] <= timing["calls"]
                and timing["measurement"] == "additional_post_tick_sidecar_wall_time_ns", "invalid Dev10 Level C capture timing")
        result["timing"] = {**timing, "sha256": timing_sha}
    if state == "incomplete" or status.get("journal") is None:
        return {**result, "available": False, "reason": "journal_not_final_or_unreadable", "issues": status.get("issues")}
    require(integer(status["accepted_rows"]) and status["accepted_rows"] <= MAX_ROWS and integer(status["dropped_rows"])
            and isinstance(status["issues"], dict) and (state != "complete" or
                (status["upstream_completed"] is True and status["dropped_rows"] == 0 and not status["issues"])),
            "invalid Dev10 Level C completeness declaration")

    def original(kind):
        name = STREAM_PATHS[kind]
        if name in seal.files:
            yield from rows(verified_artifact(bundle, receipt, name), seal.scope, expected_schema=SCHEMA)

    observations = indexes(original("observations"), lambda row: row["world_frame"])
    events = indexes(original("official_events"), event_key)
    worlds, links = {}, {}
    with checked_sidecar(folder, status) as candidates:
        for row in candidates:
            technical(row, seal.scope)
            if row["kind"] == "world_sample":
                frame = row["world_frame"]
                require(frame not in worlds, "duplicate Level C world sample")
                worlds[frame] = check_world(row, observations.get(frame))
            else:
                require(row["kind"] == "official_event_link" and event_key(row) not in links,
                        "unsupported or duplicate Dev10 Level C event link")
                links[event_key(row)] = row
    matched = 0
    reasons = Counter()
    for key, link in links.items():
        matched += check_link(link, events.get(key), worlds)
        if link["link_reason"]:
            reasons[link["link_reason"]] += 1
    return {**result, "available": True, "journal": status["journal"], "issues": status["issues"],
            "dropped_rows": status["dropped_rows"], "same_frame_observations": len(worlds.keys() & observations.keys()),
            "world_samples_without_sealed_observation": len(worlds.keys() - observations.keys()),
            "exact_canonical_event_rows": len(links), "official_rows_without_sidecar": len(events.keys() - links.keys()),
            "same_frame_candidate_event_links": matched, "event_link_missing_reasons": reasons}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sidecar", type=Path)
    for field in ("run", "attempt", "seal", "status-sha256"):
        parser.add_argument("--" + field, required=True)
    parser.add_argument("--timing-sha256")
    args = parser.parse_args()
    try:
        result = review_level_c(NativeCaptureStore(DEV10_STORE), args.run, args.attempt, args.seal,
                                args.sidecar, args.status_sha256, args.timing_sha256)
    except (ValueError, KeyError, OSError, TypeError) as error:
        parser.exit(1, f"Dev10 Level C sidecar review rejected: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
