"""Blind researcher reference reviews, isolated from evaluator and Expert review records."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from flask import abort, jsonify, request, send_file, session, url_for

from phase6_ingest import Conflict, TRANSFER_ROOT, digest_text, directory, integer, require
from phase6_live import CARLA, TEST
from phase6_native_capture import DEV10_STORE, NativeCaptureStore
from phase6_reference_media import reference_overview

REFERENCE_ROOT = TRANSFER_ROOT / "independent-reference"
ACTIONS = 250
BURDEN_SCHEMA = "phase6-independent-review-burden/v1"
BURDEN_INTERACTIONS = ("play", "pause", "seek", "frame_select", "mark")
REQUEST_ID = re.compile(r"[0-9a-f]{32}\Z")
TYPES = {
    "collision": "충돌", "near_miss": "근접 위험", "route_deviation": "경로 이탈",
    "traffic_violation": "교통 규칙 위반", "yield": "양보 관련", "stopped": "정차·진행 문제",
    "maneuver": "기동 관련", "unstable": "불안정한 움직임", "system": "관측·시스템 이상",
    "other": "기타", "unknown": "유형 미확인",
}
SCHEMA = """
    CREATE TABLE IF NOT EXISTS reference_log (
        reviewer TEXT NOT NULL, run TEXT NOT NULL, attempt TEXT NOT NULL, seal TEXT NOT NULL,
        revision INTEGER NOT NULL, operation_id TEXT NOT NULL, request_hash TEXT NOT NULL, entry TEXT NOT NULL,
        PRIMARY KEY(reviewer, run, attempt, seal, revision),
        UNIQUE(reviewer, run, attempt, seal, operation_id)
    );
    CREATE TRIGGER IF NOT EXISTS reference_no_update BEFORE UPDATE ON reference_log
        BEGIN SELECT RAISE(ABORT, 'Append-only reference ledger'); END;
    CREATE TRIGGER IF NOT EXISTS reference_no_delete BEFORE DELETE ON reference_log
        BEGIN SELECT RAISE(ABORT, 'Append-only reference ledger'); END;
"""


def as_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def changes(previous, current):
    previous, current = previous or {}, current or {}
    return {key: {"previous": previous.get(key), "current": current.get(key)}
            for key in previous.keys() | current.keys() if previous.get(key) != current.get(key)}


def project(history):
    observations = {}
    completion = None
    for entry in history:
        action = entry["action"]
        if action == "observe":
            observations[entry["observation_id"]] = entry["observation"]
        elif action == "withdraw":
            observations.pop(entry["observation_id"])
        elif action == "complete":
            completion = entry["completion"]
        elif action == "reopen":
            completion = None
    return {"revision": len(history), "observations": observations, "completion": completion, "history": history}


def id_field(value):
    require(isinstance(value, str) and REQUEST_ID.fullmatch(value), "판본 기록 식별자가 다릅니다.")
    return value


def note(value, limit):
    require(isinstance(value, str) and len(value) <= limit, "입력 길이 또는 형식이 올바르지 않습니다.")
    return value.strip()


def anchored(media, value):
    require(isinstance(value, dict) and value.keys() == {"pts_us", "world_frame", "observation_id"},
            "영상에서 실제 프레임을 선택하세요.")
    row = media.anchor(value["pts_us"])
    require(type(value["world_frame"]) is int and all(row[key] == value[key] for key in value),
            "PTS·World Frame·관측 ID가 서로 다릅니다.")
    return row


def observation(media, body):
    require(isinstance(body, dict) and body.keys() == {
        "start", "end", "evidence", "event_type", "actor", "actor_id", "worth_reviewing", "official_failure", "deferred", "note",
    }, "관찰 기록 필드가 다릅니다.")
    start, end, evidence = (anchored(media, body[key]) for key in ("start", "end", "evidence"))
    require(any(span["start"]["pts_us"] <= start["pts_us"] <= evidence["pts_us"] <= end["pts_us"] <= span["end"]["pts_us"]
                for span in media.coverage), "하나의 가시 구간 안에서 시작·근거·종료 프레임을 선택하세요.")
    event_type, worth, official, deferred = (body[key] for key in ("event_type", "worth_reviewing", "official_failure", "deferred"))
    require(isinstance(event_type, str) and event_type in TYPES and worth in ("yes", "no", "unconfirmed")
            and official in ("confirmed", "unconfirmed") and type(deferred) is bool, "관찰 판단을 선택하세요.")
    actor, actor_id = body["actor"], body["actor_id"]
    require(actor_id is None or integer(actor_id) and 0 < actor_id <= 2**53 - 1, "확인한 Actor ID 또는 미확인을 선택하세요.")
    text = note(body["note"], 600)
    require((not deferred and official != "confirmed") or text, "판단 보류 또는 공식 실패 확인의 근거를 적어 주세요.")
    return {"start": start, "end": end, "evidence": evidence, "event_type": event_type,
            "actor": (note(actor, 120) or None) if actor is not None else None, "actor_id": actor_id,
            "worth_reviewing": worth, "official_failure": official, "deferred": deferred, "note": text}


def review_burden(value):
    require(isinstance(value, dict) and value.keys() == {"schema", "foreground_ms", "interactions"}
            and value["schema"] == BURDEN_SCHEMA and integer(value["foreground_ms"])
            and value["foreground_ms"] <= 86_400_000, "판독 부담 버전 또는 전경 시간 형식이 다릅니다.")
    counts = value["interactions"]
    require(isinstance(counts, dict) and counts.keys() == set(BURDEN_INTERACTIONS)
            and all(integer(count) and count <= 1_000_000 for count in counts.values()), "판독 조작 종류 또는 횟수가 다릅니다.")
    return value


def new_entry(body, media, state):
    action = body.get("action")
    common = {"action", "operation_id", "expected_revision", "media_sha256", "manifest_sha256"}
    measured = {}
    if "review_burden" in body:
        common.add("review_burden")
        measured["review_burden"] = review_burden(body["review_burden"])
    previous = state["completion"]
    if previous and action != "reopen":
        raise Conflict("완료한 검수를 다시 연 뒤 기록을 변경하세요.")
    require(body["media_sha256"] == media.sha256, "현재 검수 영상의 해시가 다릅니다.")
    saved = state["observations"]
    if action == "observe":
        require(body.keys() == common | {"observation_id", "observation"}, "관찰 저장 요청 형식이 다릅니다.")
        key = body["observation_id"]
        if key is not None:
            id_field(key)
            require(key in saved, "현재 판본에서 수정할 관찰을 찾을 수 없습니다.")
        result = observation(media, body["observation"])
        if result in saved.values():
            raise Conflict("같은 관찰이 이미 저장되어 있습니다.")
        return {"action": action, "observation_id": key or body["operation_id"], "observation": result,
                "changes": changes(saved.get(key), result), **measured}
    if action == "withdraw":
        require(body.keys() == common | {"observation_id"}, "관찰 철회 요청 형식이 다릅니다.")
        key = id_field(body["observation_id"])
        require(key in saved, "현재 관찰 중 철회할 기록을 찾을 수 없습니다.")
        return {"action": action, "observation_id": key, "changes": changes(saved[key], None), **measured}
    if action == "complete":
        require(body.keys() == common | {"result", "confirmed_coverage"} and body["confirmed_coverage"] is True,
                "표시된 가시 구간을 확인한 후 완료하세요.")
        require(body["result"] == ("with_observations" if saved else "no_observations"),
                "현재 관찰 수와 완료 선택이 일치하지 않습니다.")
        require(media.coverage, "완료할 수 있는 가시 구간이 없습니다.")
        result = {"result": body["result"], "coverage": media.coverage, "video_state": media.state}
        return {"action": action, "completion": result, "changes": changes(None, result), **measured}
    require(action == "reopen" and body.keys() == common and previous is not None, "다시 열 완료 기록이 없습니다.")
    return {"action": action, "changes": changes(previous, None), **measured}


def v1_status(state, technical):
    reasons = ["technical_reference" if technical else "no_pre_attempt_matching_policy"]
    if state["completion"] is None:
        reasons.append("review_not_complete")
    observations = state["observations"].values()
    if any(item["deferred"] for item in observations):
        reasons.append("unresolved_review")
    if any(item["actor_id"] is None for item in observations if item["worth_reviewing"] == "yes"):
        reasons.append("positive_actor_unconfirmed")
    if any(item["worth_reviewing"] == "yes" for item in observations):
        reasons.append("half_open_route_time_and_type_mapping_unverified")
    return {"schema": "phase6-trigger-human-reference/v1", "serializable": False, "reasons": reasons}


class ReferenceLedger:
    def __init__(self, root, *, technical):
        root = Path(root).absolute()
        boundary = REFERENCE_ROOT / ("technical" if technical else "research")
        require(root.is_relative_to(boundary) and (root != boundary if technical else root == boundary),
                "독립 검수 저장소가 연구·기술 구획과 다릅니다.")
        with directory(root) as fd:
            info = os.fstat(fd)
            require(info.st_uid == os.geteuid() and info.st_mode & 0o022 == 0, "독립 검수 저장 폴더 권한이 다릅니다.")
        self.path = root / ("technical.sqlite3" if technical else "human-reference.sqlite3")
        self.kind = "synthetic_test" if technical else "researcher_reference"

    @contextmanager
    def revision_guard(self, *, write=False):
        # Use the existing ledger directory inode so the guard also works before the database exists.
        with directory(self.path.parent) as parent:
            fcntl.flock(parent, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield

    def connect(self, write=False):
        with directory(self.path.parent) as parent:
            try:
                flags = os.O_RDWR | os.O_CREAT if write else os.O_RDONLY
                fd = os.open(self.path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
            except FileNotFoundError:
                return None
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0,
                        "독립 검수 저장 파일의 권한 또는 형식이 다릅니다.")
        location = str(self.path) if write else self.path.as_uri() + "?mode=ro"
        return closing(sqlite3.connect(location, timeout=8, uri=not write))

    @staticmethod
    def history(connection, key):
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_log'").fetchone():
            return []
        rows = connection.execute(
            "SELECT entry FROM reference_log WHERE reviewer=? AND run=? AND attempt=? AND seal=? ORDER BY revision", key,
        )
        return [json.loads(row[0]) for row in rows]

    def read(self, key):
        conn = self.connect()
        if conn is None:
            return project([])
        with conn as db:
            return project(self.history(db, key))

    def append(self, key, scope, media, body):
        require(isinstance(body, dict) and integer(body.get("expected_revision")), "검수 판본 번호가 올바르지 않습니다.")
        reviewer, _, _, seal = key
        if body.get("manifest_sha256") != seal:
            raise Conflict("저장 요청과 원본 봉인이 다릅니다.")
        operation = id_field(body.get("operation_id"))
        fingerprint = sha256(as_json(body).encode()).hexdigest()
        with self.revision_guard(write=True), self.connect(write=True) as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            with db:
                history = self.history(db, key)
                prior = db.execute("SELECT request_hash FROM reference_log WHERE reviewer=? AND run=? AND attempt=? "
                                   "AND seal=? AND operation_id=?", (*key, operation)).fetchone()
                if prior:
                    if prior[0] != fingerprint:
                        raise Conflict("같은 요청 식별자에 다른 변경이 제출됐습니다.")
                    return project(history), False
                if body["expected_revision"] != len(history):
                    raise Conflict("다른 판본이 저장됐습니다. 현재 판본을 다시 불러오세요.")
                require(len(history) < ACTIONS, "이 주행의 판본 한도에 도달했습니다.")
                entry = new_entry(body, media, project(history))
                entry.update(**scope, reviewer=reviewer, manifest_sha256=seal, media_sha256=media.sha256,
                             operation_id=operation, revision=len(history) + 1, previous_revision=len(history) or None,
                             reviewed_at_utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                             record_scope=self.kind, official_statistics_eligible=False, expert_eligible=False)
                db.execute("INSERT INTO reference_log VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (*key, entry["revision"], operation, fingerprint, as_json(entry)))
                return project(history + [entry]), True


def register_reference(app, capture_root, ledger_root, *, technical, read_only):
    store = NativeCaptureStore(capture_root)
    require((technical and store.kind == TEST) or (not technical and store.kind == CARLA and store.root == DEV10_STORE),
            "공식 최초 평가와 기술 검증의 원본 저장소가 다릅니다.")
    ledger = ReferenceLedger(ledger_root, technical=technical)
    api = "/api/independent-reference-test" if technical else "/api/independent-reference"
    scope = api + "/<run>/<attempt>/<seal>"

    def lookup(run, attempt, seal):
        try:
            return store.read(run, attempt, digest_text(seal))
        except Conflict:
            abort(409)
        except (FileNotFoundError, KeyError, ValueError):
            abort(404)

    def media_for(original, receipt, folder):
        try:
            return reference_overview(store, original, receipt, folder)
        except (FileNotFoundError, KeyError, ValueError):
            abort(409)

    @app.get("/")
    def reference_page():
        return app.send_static_file("independent-reference.html")

    @app.get(api)
    def reference_attempts():
        items = store.listing(0, 50)
        require(items["total"] <= 50, "검수 대상 목록 범위를 벗어났습니다.")
        return jsonify(technical=technical, types=TYPES, attempts=sorted([
            {"route": item["route_id"], "url": url_for("reference_attempt", run=item["evaluation_run_id"],
             attempt=item["attempt_id"], seal=item["manifest_sha256"])} for item in items["attempts"]
        ], key=lambda item: item["route"]))

    @app.route(scope, methods=["GET", "POST"])
    def reference_attempt(run, attempt, seal):
        original, receipt, folder = lookup(run, attempt, seal)
        media = media_for(original, receipt, folder)
        key = (session["username"], run, attempt, seal)
        if request.method == "POST":
            if read_only:
                abort(403)
            if media is None:
                abort(409)
            try:
                state, created = ledger.append(key, original.scope, media, request.get_json())
            except Conflict as error:
                return jsonify(error=str(error)), 409
            return jsonify(state=state, v1_export=v1_status(state, technical)), (201 if created else 200)
        state = ledger.read(key)
        return jsonify(route=original.scope["route_id"], technical=technical,
                       manifest_sha256=original.digest,
                       write_enabled=not read_only and bool(media and media.coverage), state=state,
                       v1_export=v1_status(state, technical),
                       media={"state": media.state, "sha256": media.sha256, "frames": media.frames,
                              "coverage": media.coverage, "url": url_for("reference_video", run=run, attempt=attempt, seal=seal)}
                             if media else None)

    @app.get(scope + "/video")
    def reference_video(run, attempt, seal):
        media = media_for(*lookup(run, attempt, seal))
        if media is None:
            abort(404)
        source = BytesIO(media.source) if isinstance(media.source, bytes) else media.source
        return send_file(source, mimetype="video/mp4", conditional=True, etag=media.sha256)
