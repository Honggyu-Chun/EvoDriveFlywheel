"""Export a read-only descriptive handoff for one first-Dev10 independent reviewer."""

import argparse
from collections import Counter
from dataclasses import dataclass
from getpass import getpass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

from phase6_capture_browser import content_sha
from phase6_capture_index import read_frame, readable_index
from phase6_frozen_sim import DEV10_PLAN_SHA, dev10_plan
from phase6_independent_reference import (
    ACTIONS, BURDEN_INTERACTIONS, BURDEN_SCHEMA, REFERENCE_ROOT, ReferenceLedger, as_json, id_field,
    new_entry, project, v1_status,
)
from phase6_ingest import json_object, require
from phase6_live import CARLA
from phase6_native_capture import DEV10_STORE, NativeCaptureStore
from phase6_reference_media import CLOCKS, ReferenceMedia, reference_overview

RESEARCH_ROOT = REFERENCE_ROOT / "research"
RESEARCH_SCOPE = "researcher_reference"
ANCHOR_FIELDS = ("pts_us", "world_frame", "observation_id")
SOURCE_CLOCKS = (*CLOCKS, "observation_id")


@dataclass(frozen=True)
class Target:
    scope: dict
    seal_sha: str
    media: ReferenceMedia | None

    @property
    def key(self):
        return self.scope["evaluation_run_id"], self.scope["attempt_id"], self.seal_sha


def verify_media(store, folder, receipt, media):
    if media is None:
        return
    if isinstance(media.source, bytes):
        checksum = sha256(media.source).hexdigest()
    else:
        require(isinstance(media.source, Path) and media.source.resolve(strict=True) == media.source,
                "검수 영상의 파일 경로가 다릅니다.")
        checksum = content_sha(media.source)
    require(checksum == media.sha256, "검수 영상의 실제 SHA-256이 다릅니다.")
    with readable_index(store.index(folder, receipt)) as db:
        for frame in media.frames:
            original = read_frame(db, frame["world_frame"])
            require(original and all(original["observation"][field] == frame[field] for field in SOURCE_CLOCKS),
                    "검수 영상과 봉인의 World Frame·관측·시계가 다릅니다.")


def official_targets(store):
    require(store.root == DEV10_STORE and store.kind == CARLA, "공식 최초 Dev10 전용 저장소를 사용하세요.")
    plan = dev10_plan()["route_ids"]
    listing = store.listing(0, 50)
    by_route = {receipt["route_id"]: receipt for receipt in listing["attempts"]}
    require(listing["total"] == len(by_route) == len(plan) == len(set(plan)) == 10 and set(by_route) == set(plan),
            "공식 최초 Dev10의 계획과 봉인 10개가 일치하지 않습니다.")
    targets = []
    for route in plan:
        item = by_route[route]
        seal, receipt, folder = store.read(item["evaluation_run_id"], item["attempt_id"], item["manifest_sha256"])
        require(seal.scope["route_id"] == route and receipt["evaluation_cohort"] == "dev10_first_capture"
                and receipt["evaluation_batch_id"] == listing["attempts"][0]["evaluation_batch_id"],
                "최초 Dev10 평가 구획과 다릅니다.")
        media = reference_overview(store, seal, receipt, folder)
        verify_media(store, folder, receipt, media)
        targets.append(Target(seal.scope, seal.digest, media))
    return targets


def selected_histories(ledger, reviewer, targets):
    histories = {target.key: [] for target in targets}
    conn = ledger.connect() if ledger else None
    if conn is None:
        return "absent", histories
    with conn as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_log'").fetchone():
            return "no_saved_records", histories
        for run, attempt, seal, revision, operation, raw in db.execute(
            "SELECT run, attempt, seal, revision, operation_id, entry FROM reference_log WHERE reviewer=? "
            "ORDER BY run, attempt, seal, revision", (reviewer,),
        ):
            key = run, attempt, seal
            require(key in histories, "선택한 판독의 기록이 공식 최초 봉인 범위를 벗어납니다.")
            entries = histories[key]
            item = json_object(raw.encode())
            require(revision == item.get("revision") == len(entries) + 1 <= ACTIONS
                    and item.get("operation_id") == operation, "저장된 판본 또는 작업 식별자가 다릅니다.")
            entries.append(item)
    return "present", histories


def replay_history(target, history, reviewer, record_scope):
    state, invalidations = project([]), []
    completion_revision = None
    operations = set()
    for current, entry in enumerate(history):
        require(target.media is not None and all(entry.get(key) == value for key, value in target.scope.items())
                and entry.get("reviewer") == reviewer and entry.get("manifest_sha256") == target.seal_sha
                and entry.get("media_sha256") == target.media.sha256 and entry.get("record_scope") == record_scope
                and entry.get("expert_eligible") is False and entry.get("official_statistics_eligible") is False,
                "판독 기록의 출처, 봉인 또는 영상이 다릅니다.")
        previous = current or None
        require(type(entry["revision"]) is int and entry["revision"] == current + 1
                and type(entry["previous_revision"]) is type(previous) and entry["previous_revision"] == previous,
                "판독 판본 순서가 다릅니다.")
        action = entry["action"]
        operation = id_field(entry["operation_id"])
        require(operation not in operations, "저장된 작업 식별자가 중복됩니다.")
        operations.add(operation)
        body = {"action": action, "operation_id": operation, "expected_revision": current,
                "manifest_sha256": target.seal_sha, "media_sha256": target.media.sha256}
        if "review_burden" in entry:
            body["review_burden"] = entry["review_burden"]
        if action == "observe":
            saved = entry["observation"]
            projected = {**saved, **{name: {key: saved[name][key] for key in ANCHOR_FIELDS}
                                    for name in ("start", "end", "evidence")}}
            identity = entry["observation_id"]
            body.update(observation=projected, observation_id=identity if identity in state["observations"] else None)
        elif action == "withdraw":
            body["observation_id"] = entry["observation_id"]
        elif action == "complete":
            body.update(result=entry["completion"]["result"], confirmed_coverage=True)
        verified = new_entry(body, target.media, state)
        require(all(as_json(entry.get(key)) == as_json(value) for key, value in verified.items()),
                "기록된 관찰 Anchor·가시 구간 또는 판독 변경이 다릅니다.")
        if action == "complete":
            completion_revision = entry["revision"]
        elif action == "reopen":
            invalidations.append({"completion_revision": completion_revision, "reopened_at_revision": entry["revision"],
                                  "completion_result": state["completion"]["result"]})
            completion_revision = None
        state = project(history[:current + 1])
    return state, invalidations


def clock(frame):
    return {key: frame[key] for key in (*ANCHOR_FIELDS, "simulation_time_us", "route_time_us")}


def spans(media, coverage):
    if media is None:
        return []
    index = {frame["pts_us"]: position for position, frame in enumerate(media.frames)}
    result = []
    for span in coverage:
        start, end = span["start"], span["end"]
        samples = media.frames[index[start["pts_us"]]:index[end["pts_us"]] + 1]
        result.append({"first_sample": clock(start), "last_sample": clock(end), "sample_count": len(samples),
                       "samples_with_missing_cameras": sum(bool(frame["missing_cameras"]) for frame in samples)})
    return result


def summarize_burden(histories, record_scope):
    total_ms = measured_revisions = saved_revisions = measured_routes = saved_routes = 0
    counts = Counter(dict.fromkeys((*BURDEN_INTERACTIONS, "save", "withdraw", "complete", "reopen"), 0))
    for history in histories:
        saved_routes += bool(history)
        saved_revisions += len(history)
        measured = [entry for entry in history if "review_burden" in entry]
        measured_routes += bool(measured)
        measured_revisions += len(measured)
        for entry in measured:
            data = entry["review_burden"]
            total_ms += data["foreground_ms"]
            counts.update(data["interactions"])
            counts["save" if entry["action"] == "observe" else entry["action"]] += 1
    return {
        "review_duration_seconds": total_ms / 1000 if measured_revisions else None,
        "interaction_count": sum(counts.values()) if measured_revisions else None,
        "review_burden": {
            "schema": BURDEN_SCHEMA, "record_scope": record_scope,
            "status": "saved_segments_only" if measured_revisions else "unmeasured",
            "foreground_ms": total_ms if measured_revisions else None,
            "interaction_types": dict(counts) if measured_revisions else None,
            "measured_routes": measured_routes, "routes_with_saved_revisions": saved_routes,
            "measured_revisions": measured_revisions, "saved_revisions": saved_revisions,
            "unmeasured_saved_revisions": saved_revisions - measured_revisions,
            "includes_unsaved_segments": False,
        },
    }


def target_summary(target, history, reviewer, record_scope):
    state, invalidations = replay_history(target, history, reviewer, record_scope)
    completion = state["completion"]
    media = target.media
    visible = spans(media, media.coverage if media else ())
    completed = spans(media, completion["coverage"] if completion else ())
    fields = ("event_type", "actor_id", "worth_reviewing", "deferred")
    observations = [{**{key: item[key] for key in fields}, "reviewer_official_failure_judgment": item["official_failure"],
                     **{key: clock(item[key]) for key in ("start", "end", "evidence")}}
                    for item in state["observations"].values()]
    observations.sort(key=lambda item: (item["start"]["pts_us"], item["end"]["pts_us"], item["event_type"]))
    return {
        **target.scope, "manifest_sha256": target.seal_sha,
        "video_sha256": media.sha256 if media else None, "video_state": media.state if media else "unavailable",
        "presentation_sample_count": len(media.frames) if media else None, "visible_spans": visible,
        "visible_sample_count": sum(span["sample_count"] for span in visible) if media else None,
        "status": "complete" if completion else "in_progress" if history else "not_started",
        "saved_revision_count": len(history), "invalidated_completions": invalidations,
        "completion_result": completion["result"] if completion else None,
        "completed_spans": completed, "completed_sample_count": sum(span["sample_count"] for span in completed) if completion else None,
        "observations": observations, "observation_count": len(observations) if history else None,
        "observation_types": dict(Counter(item["event_type"] for item in observations)) if history else None,
        "unconfirmed_actor_count": sum(item["actor_id"] is None for item in observations) if history else None,
        "deferred_count": sum(item["deferred"] for item in observations) if history else None,
        "v1_export": v1_status(state, record_scope != RESEARCH_SCOPE),
        **summarize_burden((history,), record_scope),
    }


def research_ledger():
    try:
        ledger = ReferenceLedger(RESEARCH_ROOT, technical=False)
    except FileNotFoundError:
        ledger = None
    require(ledger is None or (ledger.kind == RESEARCH_SCOPE and ledger.path == RESEARCH_ROOT / "human-reference.sqlite3"),
            "공식 연구 판독 원장을 사용하세요.")
    return ledger


def research_report(reviewer):
    require(isinstance(reviewer, str) and 0 < len(reviewer) <= 128, "한 명의 판독 사용자를 지정하세요.")
    ledger = research_ledger()
    targets = official_targets(NativeCaptureStore(DEV10_STORE))
    ledger_state, histories = selected_histories(ledger, reviewer, targets)
    routes = [target_summary(item, histories[item.key], reviewer, RESEARCH_SCOPE) for item in targets]
    count = Counter(row["status"] for row in routes)
    return {
        "schema": "phase6-descriptive-reference-handoff/v1",
        "purpose": "descriptive_independent_review", "evaluation_batch_id": targets[0].scope["evaluation_batch_id"],
        "plan_sha256": DEV10_PLAN_SHA, "planned_route_count": len(routes), "ledger_state": ledger_state,
        "route_counts": {status: count[status] for status in ("not_started", "in_progress", "complete")},
        "completed_without_observations": sum(row["completion_result"] == "no_observations" for row in routes),
        "sample_basis": "discrete_verified_presentation_samples_inclusive_endpoints",
        **summarize_burden(histories.values(), RESEARCH_SCOPE),
        "confirmatory_eligible": False, "confirmatory_reason": "no_pre_attempt_matching_policy",
        "routes": routes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewer", help="판독 사용자 이름. 생략하면 화면에 표시하지 않고 입력받습니다.")
    args = parser.parse_args()
    try:
        reviewer = args.reviewer if args.reviewer is not None else getpass("독립 판독 사용자 이름: ")
        report = research_report(reviewer)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, EOFError):
        parser.exit(2, "기술 요약을 생성하지 못했습니다. 승인 저장소·영상과 판독 원장의 일관성을 확인하세요.\n")
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
