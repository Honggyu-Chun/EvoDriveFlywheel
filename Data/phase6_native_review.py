"""Revisioned human judgments on pinned official Native diagnoses."""

from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat

from flask import abort, request, session

from phase6_independent_reference import REFERENCE_ROOT, ReferenceLedger, as_json, id_field
from phase6_ingest import Conflict, TRANSFER_ROOT, digest_text, directory, identifier, integer, require
from phase6_live import CARLA
from phase6_native_capture import DEV10_STORE
from phase6_review import CAUSES, JUDGMENTS, text_field

REVIEW_ROOT = TRANSFER_ROOT / "native-diagnosis-review"
REVISION_LIMIT = 250
CHANGE_FIELDS = ("judgment", "candidate_causes", "reason", "note", "evidence", "diagnosis_sha256", "rule_set_version")
SUBMISSION_FIELDS = {"run", "attempt", "manifest_sha256", "event_id", "event_revision", "diagnosis_sha256",
                     "rule_set_version", "expected_revision", "operation_id", "judgment", "candidate_causes",
                     "reason", "note", "evidence"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS native_diagnosis_log (
    run TEXT NOT NULL, attempt TEXT NOT NULL, manifest_sha256 TEXT NOT NULL, event_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0), reviewer TEXT NOT NULL, operation_id TEXT NOT NULL,
    request_sha256 TEXT NOT NULL, entry TEXT NOT NULL,
    PRIMARY KEY (run, attempt, manifest_sha256, event_id, revision),
    UNIQUE (run, attempt, manifest_sha256, event_id, reviewer, operation_id)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS native_diagnosis_no_update BEFORE UPDATE ON native_diagnosis_log
    BEGIN SELECT RAISE(ABORT, 'Native diagnosis review is append-only'); END;
CREATE TRIGGER IF NOT EXISTS native_diagnosis_no_delete BEFORE DELETE ON native_diagnosis_log
    BEGIN SELECT RAISE(ABORT, 'Native diagnosis review is append-only'); END;
"""


def completion_basis(key, state):
    # The current completion is an original ledger entry. Only its revision and a scoped digest leave this boundary.
    entry = state["history"][-1] if state["history"] else {}
    revision = state["revision"]
    require(integer(revision) and revision > 0 and integer(entry.get("revision")) and entry["revision"] == revision
            and isinstance(state["completion"], dict) and entry.get("action") == "complete" and entry.get("completion") == state["completion"]
            and entry.get("record_scope") == "researcher_reference"
            and tuple(entry.get(field) for field in ("reviewer", "evaluation_run_id", "attempt_id", "manifest_sha256")) == key,
            "독립 판독 완료 출처가 현재 원장과 일치하지 않습니다.")
    identity = {"scope": key, "revision": revision, "operation_id": id_field(entry["operation_id"]),
                "media_sha256": digest_text(entry["media_sha256"]), "completion": entry["completion"]}
    return {"revision": revision, "evidence_sha256": sha256(as_json(identity).encode()).hexdigest()}


def require_completion_match(body, basis):
    if basis is None:
        return
    submitted = body.get("independent_completion") if isinstance(body, dict) else None
    if not isinstance(submitted, dict) or not integer(submitted.get("revision")) or submitted != basis:
        raise Conflict("독립 판독 완료 판본이나 근거가 변경됐습니다. 검수 이력을 다시 불러오세요.")


def review_history(history, basis):
    if basis is None:
        return history
    def status(entry):
        prior = entry.get("independent_completion")
        return "legacy_unrecorded" if prior is None else "current" if prior == basis else "previous"
    return [{**entry, "independent_completion_status": status(entry)} for entry in history]


def review_context(store, seal, receipt, folder, diagnostic):
    doc = diagnostic.document
    event = store.query(folder, receipt, "event", doc["event_id"])["official"]
    require(event is not None and integer(event["revision"]), "원본 공식 사건 판본이 없습니다.")
    evidence = {}
    for world, clocks in diagnostic.anchors.items():
        detail = store.query(folder, receipt, "frame", world)
        obs = detail["observation"] if detail else None
        require(obs is not None and obs.get("observation_state") == "observed" and obs.get("observation_id")
                and all(obs[key] == value for key, value in clocks.items()), "진단의 원본 관측 Frame이 다릅니다.")
        references = [{"control_id": row["control_id"], "prediction_id": row.get("prediction_id")}
                      for row in detail["controls"] if row["record_kind"] == "applied"]
        evidence[world] = {**clocks, "observation_id": obs["observation_id"], "applied_references": references}
    return {
        "run": seal.scope["evaluation_run_id"], "attempt": seal.scope["attempt_id"],
        "manifest_sha256": seal.digest, "event_id": event["event_id"], "event_revision": event["revision"],
        "diagnosis_sha256": diagnostic.sha, "rule_set_version": doc["rule_set_version"],
        "rule_versions": {row["rule_id"]: row["rule_version"] for row in doc["diagnostics"]},
        "automatic_candidates": doc["root_cause_candidates"],
        "can_confirm": any(row["evidence_status"] in ("SUPPORTED", "NOT_SUPPORTED") for row in doc["diagnostics"]),
        "evidence_frames": evidence, "source_kind": CARLA,
    }


def make_entry(body, context, reviewer, scope, previous):
    judgment = body["judgment"]
    require(isinstance(judgment, str) and judgment in JUDGMENTS, "검수 판단을 선택하세요.")
    reason, note = text_field(body, "reason", 600), text_field(body, "note", 1200)
    causes = body["candidate_causes"]
    require(isinstance(causes, list) and all(isinstance(cause, str) and cause in CAUSES for cause in causes)
            and len(causes) == len(set(causes)), "원인 후보가 올바르지 않습니다.")
    automatic = context["automatic_candidates"]
    if judgment == "add_cause":
        require(causes and not set(automatic).intersection(causes), "새 원인 후보를 선택하세요.")
    elif judgment == "partial_revision":
        require(causes or reason, "수정된 원인 후보 또는 변경 이유를 입력하세요.")
    else:
        require(not causes, "원인 후보는 일부 수정과 추가 원인 후보에서 선택할 수 있습니다.")
    require(judgment not in ("missed_event", "insufficient_evidence") or reason, "미탐지 사건 또는 증거 부족 이유를 입력하세요.")
    require(judgment != "confirm" or context["can_confirm"], "동의할 수 있는 검증된 자동 판단이 없습니다.")
    evidence = body["evidence"]
    if evidence is None:
        require(judgment in ("insufficient_evidence", "defer"), "원본 근거 Frame을 선택하세요.")
    else:
        require(isinstance(evidence, dict) and integer(evidence.get("world_frame")), "원본 근거 Frame을 선택하세요.")
        actual = context["evidence_frames"].get(evidence["world_frame"])
        require(actual is not None and as_json(evidence) == as_json(actual), "근거 Frame, 관측 또는 적용 계획이 다릅니다.")
    fields = ("run", "attempt", "manifest_sha256", "event_id", "event_revision", "diagnosis_sha256",
              "rule_set_version", "rule_versions", "source_kind")
    revision = previous.get("review_revision", 0)
    entry = {
        **{key: context[key] for key in fields},
        "review_revision": revision + 1, "previous_revision": revision or None, "reviewer": reviewer,
        "reviewed_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "operation_id": body["operation_id"], "judgment": judgment, "candidate_causes": causes,
        "reason": reason, "note": note, "evidence": evidence, "record_scope": scope,
        "diagnosis_comparison": {"human_judgment": judgment, "automatic_candidates": automatic, "human_candidates": causes},
        "official_statistics_eligible": False, "expert_eligible": False,
    }
    if "independent_completion" in context:
        entry["independent_completion"] = context["independent_completion"]
    entry["changes"] = {key: {"previous": previous.get(key), "current": entry[key]}
                        for key in CHANGE_FIELDS if previous.get(key) != entry[key]}
    return entry


class NativeDiagnosisLedger:
    def __init__(self, root, *, technical):
        root = Path(root).absolute()
        boundary = REVIEW_ROOT / ("technical" if technical else "research")
        require((root != boundary and root.is_relative_to(boundary)) if technical else root == boundary,
                "Native 진단 원장 경로가 연구·기술 구획에 맞지 않습니다.")
        with directory(root) as parent:
            info = os.fstat(parent)
            require(info.st_uid == os.geteuid() and not info.st_mode & 0o077, "Native 진단 원장 폴더는 소유자 전용이어야 합니다.")
        self.path = root / ("technical-diagnosis.sqlite3" if technical else "researcher-diagnosis.sqlite3")
        self.scope = "native_diagnosis_technical" if technical else "native_diagnosis_researcher"

    def connect(self, *, write=False):
        with directory(self.path.parent) as parent:
            try:
                flags = os.O_RDWR | os.O_CREAT if write else os.O_RDONLY
                fd = os.open(self.path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
            except FileNotFoundError:
                return None
            try:
                info = os.fstat(fd)
                require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                        "Native 진단 원장 파일은 소유자 전용 일반 파일이어야 합니다.")
            finally:
                os.close(fd)
        location = str(self.path) if write else self.path.as_uri() + "?mode=ro"
        return closing(sqlite3.connect(location, timeout=8, uri=not write))

    @staticmethod
    def key(context):
        return tuple(context[key] for key in ("run", "attempt", "manifest_sha256", "event_id"))

    @staticmethod
    def history(db, key):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_diagnosis_log'").fetchone():
            return []
        return [json.loads(entry) for entry, in db.execute(
            "SELECT entry FROM native_diagnosis_log WHERE run=? AND attempt=? AND manifest_sha256=? AND event_id=? "
            "ORDER BY revision", key,
        )]

    def read(self, context):
        conn = self.connect()
        if conn is None:
            return []
        with conn as db:
            return self.history(db, self.key(context))

    def append(self, context, body, reviewer):
        fields = SUBMISSION_FIELDS
        if self.scope == "native_diagnosis_researcher":
            basis = context["independent_completion"]
            require_completion_match(body, basis)
            fields = fields | {"independent_completion"}
        require(isinstance(body, dict) and body.keys() == fields, "검수 요청에 필요한 항목이 다릅니다.")
        require(integer(body["expected_revision"]) and integer(body["event_revision"]), "검수 판본 번호가 올바르지 않습니다.")
        bindings = ("run", "attempt", "manifest_sha256", "event_id", "event_revision", "diagnosis_sha256", "rule_set_version")
        if any(body[key] != context[key] for key in bindings):
            raise Conflict("사건, 원본 봉인 또는 진단 판본이 다릅니다. 다시 불러오세요.")
        operation = id_field(body["operation_id"])
        fingerprint = sha256(as_json(body).encode()).hexdigest()
        key = self.key(context)
        with self.connect(write=True) as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            with db:
                prior = db.execute(
                    "SELECT request_sha256, entry FROM native_diagnosis_log WHERE run=? AND attempt=? AND manifest_sha256=? "
                    "AND event_id=? AND reviewer=? AND operation_id=?", (*key, reviewer, operation),
                ).fetchone()
                if prior:
                    if prior[0] != fingerprint:
                        raise Conflict("같은 요청 식별자에 다른 내용이 제출됐습니다.")
                    return json.loads(prior[1]), False
                history = self.history(db, key)
                if body["expected_revision"] != len(history):
                    raise Conflict("다른 판본이 저장됐습니다. 현재 판본을 다시 불러오세요.")
                require(len(history) < REVISION_LIMIT, "이 사건의 판본 한도에 도달했습니다.")
                entry = make_entry(body, context, reviewer, self.scope, history[-1] if history else {})
                db.execute("INSERT INTO native_diagnosis_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (*key, entry["review_revision"], reviewer, operation, fingerprint, as_json(entry)))
        return entry, True


class NativeDiagnosisAccess:
    """Keep the diagnosis app apart from the blind reference and Expert applications."""

    def __init__(self, store, root, *, technical, approved_reviewer):
        require(store.root == DEV10_STORE and store.kind == CARLA, "공식 최초 평가 전용 저장소가 필요합니다.")
        self.technical = technical
        self.approved_reviewer = approved_reviewer
        self.ledger = NativeDiagnosisLedger(root, technical=technical)
        self.independent = None if technical else ReferenceLedger(REFERENCE_ROOT / "research", technical=False)

    def enforce(self, run, attempt, digest, *, bind_completion=False):
        if session.get("username") != self.approved_reviewer:
            abort(403)
        if self.independent is None:
            return None
        key = (self.approved_reviewer, identifier(run), identifier(attempt), digest_text(digest))
        state = self.independent.read(key)
        if state["completion"] is None:
            abort(403, description="동일 계정으로 이 주행의 독립 판독을 완료해야 합니다.")
        return completion_basis(key, state) if bind_completion else None

    @contextmanager
    def review_basis(self, run, attempt, digest, *, write):
        # Keep the same completion valid until the separate Native write commits.
        guard = self.independent.revision_guard() if write and self.independent is not None else nullcontext()
        with guard:
            yield self.enforce(run, attempt, digest, bind_completion=True)

    def restrict_app(self, app):
        @app.before_request
        def diagnosis_only():
            if not request.path.startswith("/api/") or request.endpoint in ("login", "logout"):
                return
            args = request.view_args or {}
            if request.path.startswith("/api/pilot/") and {"run", "attempt", "digest"} <= args.keys():
                if request.endpoint == "pilot_comparison":
                    abort(404)
                if request.endpoint != "pilot_diagnosis_review":
                    self.enforce(args["run"], args["attempt"], args["digest"])
                return
            if request.endpoint in ("failure_queue_attempt", "failure_queue_replay"):
                if request.endpoint == "failure_queue_replay" and request.args.get("source") != "native":
                    abort(404)
                self.enforce(*(request.args.get(key) for key in ("run", "attempt", "sha")))
                return
            abort(404)
