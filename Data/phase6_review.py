"""Append-only human review of sealed evaluation evidence."""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat

from phase6_evidence import FIXTURE_KIND
from phase6_ingest import Conflict, WAVE4_ROOT, directory, integer, require


JUDGMENTS = {
    "confirm": "자동 진단에 동의",
    "partial_revision": "일부 수정",
    "add_cause": "추가 원인 후보",
    "false_positive": "False Positive",
    "missed_event": "중요한 미탐지 이벤트",
    "insufficient_evidence": "Evidence 부족",
    "defer": "판단 보류",
}
CAUSES = {
    "PERCEPTION_SUSPECTED": "인지 이상 의심",
    "SPATIAL_PLANNING_SUSPECTED": "공간 경로 이상 의심",
    "TEMPORAL_PLANNING_SUSPECTED": "시간별 경로 이상 의심",
    "SPEED_PLANNING_SUSPECTED": "속도 계획 이상 의심",
    "CONTROL_SUSPECTED": "제어 이상 의심",
    "NAVIGATION_INTENT_SUSPECTED": "경로 의도 이상 의심",
    "OBSERVATION_OR_SYSTEM_ERROR": "관측 또는 시스템 이상",
    "UNKNOWN": "원인 미확인",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS human_reviews (
    run TEXT NOT NULL,
    attempt TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    event_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    entry TEXT NOT NULL,
    PRIMARY KEY (run, attempt, manifest_sha256, event_id, revision)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS immutable_review_update BEFORE UPDATE ON human_reviews
BEGIN SELECT RAISE(ABORT, 'Human review is append-only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_review_delete BEFORE DELETE ON human_reviews
BEGIN SELECT RAISE(ABORT, 'Human review is append-only'); END;
"""


def event_context(bundle, event_id):
    events = [row for row in bundle.records["official_events"] if row["event_id"] == event_id]
    if not events:
        return None
    event = max(events, key=lambda row: row["revision"])
    diagnoses = bundle.evidence["diagnoses"] if bundle.evidence else []
    diagnosis = next((row for row in diagnoses
                      if (row["event_id"], row["event_revision"]) == (event_id, event["revision"])), None)
    frames = set(video["world_frame"] for video in bundle.evidence["timeline"]["frames"]) if bundle.evidence else set()
    event_frames = {event.get("occurred_world_frame"), event.get("first_seen_world_frame")} & frames
    return {
        "event": event,
        "automatic_diagnosis": diagnosis,
        "evidence_state": diagnosis["evidence_state"] if diagnosis else "insufficient",
        "evidence_world_frames": diagnosis["evidence_world_frames"] if diagnosis else sorted(event_frames),
    }


def frame_payload(bundle, world_frame):
    records = bundle.records
    observation = next((row for row in records["observations"] if row["world_frame"] == world_frame), None)
    if observation is None:
        return None
    predictions = [row for row in records["predictions"] if row["world_frame"] == world_frame]
    controls = [row for row in records["controls"] if row["world_frame"] == world_frame]
    references = [{"control_id": row["control_id"], "prediction_id": row["prediction_id"]}
                  for row in controls if row["record_kind"] == "applied"]
    used = {row["prediction_id"] for row in references}
    return {"manifest_sha256": bundle.digest, "observation": observation, "predictions": predictions,
            "controls": controls, "applied_prediction_references": [
                row for row in records["predictions"] if row["prediction_id"] in used
            ], "evidence_identity": {"world_frame": world_frame,
                                     "observation_id": observation["observation_id"],
                                     "applied_references": references}}


def existing_reviews(root):
    return HumanReviewStore(root) if root != WAVE4_ROOT and root.is_relative_to(WAVE4_ROOT) else None


def review_key(bundle, event_id):
    return (bundle.manifest["evaluation_run_id"], bundle.manifest["attempt_id"], bundle.digest, event_id)


def text_field(body, field, limit):
    value = body.get(field, "")
    require(isinstance(value, str) and len(value) <= limit, f"Invalid review {field}")
    return value.strip()


def review_entry(bundle, context, expected, body, reviewer):
    require(isinstance(body, dict), "Review object required")
    event = context["event"]
    if body.get("manifest_sha256") != bundle.digest or body.get("event_revision") != event["revision"]:
        raise Conflict("Evaluation evidence or event changed. Reload the review.")
    if body.get("expected_revision") != expected:
        raise Conflict("Another review revision exists. Reload before saving.")
    require(integer(body.get("expected_revision")) and integer(body.get("event_revision")), "Review revisions must be integers")
    judgment = body.get("judgment")
    require(isinstance(judgment, str) and judgment in JUDGMENTS, "Select a valid review judgment")
    note = text_field(body, "note", 1200)
    reason = text_field(body, "reason", 600)
    selected_causes = body.get("candidate_causes", [])
    require(isinstance(selected_causes, list) and all(isinstance(cause, str) and cause in CAUSES for cause in selected_causes)
            and len(set(selected_causes)) == len(selected_causes), "Invalid candidate causes")
    original = context["automatic_diagnosis"]
    original_causes = original["automatic_diagnosis"]["candidate_causes"] if original else []
    if judgment == "add_cause":
        require(selected_causes and not set(original_causes).intersection(selected_causes), "Select a new cause candidate")
    elif judgment == "partial_revision":
        require(selected_causes or reason, "Select revised causes or enter a reason for the change")
    else:
        require(not selected_causes, "Cause selection is reserved for cause changes")
    require(judgment not in ("missed_event", "insufficient_evidence") or reason, "Describe the missing event or evidence")
    require(judgment != "confirm" or original and context["evidence_state"] != "insufficient",
            "No supported automatic diagnosis available to confirm")
    evidence = body.get("evidence")
    if evidence is None:
        require(judgment in ("insufficient_evidence", "defer"), "Select a recorded evidence frame")
    else:
        require(isinstance(evidence, dict) and integer(evidence.get("world_frame")), "Evidence World Frame required")
        world_frame = evidence["world_frame"]
        require(world_frame in context["evidence_world_frames"], "Frame lies outside this event's sealed evidence")
        frame = frame_payload(bundle, world_frame)
        require(frame is not None and frame["evidence_identity"] == evidence,
                "Evidence observation or applied prediction identity mismatch")
        if judgment not in ("insufficient_evidence", "defer"):
            require(evidence["observation_id"] is not None, "Frame has no observed input")
    require(isinstance(reviewer, str) and reviewer, "Authenticated reviewer required")
    run, attempt, digest, event_id = review_key(bundle, event["event_id"])
    return {
        "run": run, "attempt": attempt, "manifest_sha256": digest, "event_id": event_id,
        "event_revision": event["revision"], "review_revision": expected + 1,
        "previous_revision": expected or None, "reviewer": reviewer,
        "reviewed_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "judgment": judgment, "reason": reason, "note": note, "evidence": evidence,
        "candidate_causes": selected_causes,
        "automatic_diagnosis": original, "evidence_state": context["evidence_state"],
        "diagnosis_comparison": {"human_judgment": judgment, "automatic_candidates": original_causes,
                                 "human_candidates": selected_causes},
        "record_scope": "synthetic_test", "statistics_eligible": False, "expert_eligible": False,
    }


class HumanReviewStore:
    def __init__(self, root):
        root = Path(root).absolute()
        require(root != WAVE4_ROOT and root.is_relative_to(WAVE4_ROOT), "Test review storage must be inside Wave 4")
        with directory(root):
            self.root = root
        self.path = root / "synthetic_test_reviews.sqlite3"

    def connect(self, *, write=False):
        require(not self.path.is_symlink(), "Review database must be a direct file")
        if write:
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                require(stat.S_ISREG(os.fstat(fd).st_mode), "Review database must be a regular file")
            finally:
                os.close(fd)
        target = self.path if write else self.path.as_uri() + "?mode=ro"
        return closing(sqlite3.connect(target, timeout=10, uri=not write))

    @staticmethod
    def history(connection, key):
        rows = connection.execute(
            "SELECT entry FROM human_reviews WHERE run=? AND attempt=? AND manifest_sha256=? AND event_id=? ORDER BY revision", key
        )
        return [json.loads(row[0]) for row in rows]

    def read(self, bundle, event_id):
        if not self.path.exists():
            return []
        with self.connect() as connection:
            table = connection.execute("SELECT 1 FROM sqlite_master WHERE name='human_reviews'").fetchone()
            return self.history(connection, review_key(bundle, event_id)) if table else []

    def append(self, bundle, context, body, reviewer):
        require(bundle.manifest.get("evidence_kind") == FIXTURE_KIND, "Explicit synthetic test evidence required")
        key = review_key(bundle, context["event"]["event_id"])
        with self.connect(write=True) as connection:
            # Hold a database write lock from revision read through append.
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            with connection:
                history = self.history(connection, key)
                previous = history[-1] if history else {}
                entry = review_entry(bundle, context, previous.get("review_revision", 0), body, reviewer)
                entry["changes"] = {field: {"previous": previous.get(field), "current": entry[field]}
                                    for field in ("judgment", "candidate_causes", "reason", "note", "evidence")
                                    if previous.get(field) != entry[field]}
                connection.execute("INSERT INTO human_reviews VALUES (?, ?, ?, ?, ?, ?)",
                                   (*key, entry["review_revision"], json.dumps(entry, ensure_ascii=False, allow_nan=False)))
        return entry
