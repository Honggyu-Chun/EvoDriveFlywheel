"""Audit review edits and publish immutable files selecting an exact training set."""

import argparse
import collections
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from raw import COLLECTION_ID, confined, read_json, sha256, verify, write_json


VERSION = re.compile(r"v[0-9]{4,}\Z")
POLICY = Path(__file__).with_name("policy.json")


def now():
    return datetime.now(timezone.utc).isoformat()


def dumps(value):
    return json.dumps(value, sort_keys=True, allow_nan=False)


class Repository:
    def __init__(self, root):
        self.root = root.resolve()
        self.reviews = confined(self.root, "reviews")
        self.reviews.mkdir(parents=True, exist_ok=True)
        self.path = confined(self.root, "reviews/audit.sqlite")
        with self.session() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS audit (
                revision INTEGER PRIMARY KEY,
                collection TEXT NOT NULL, target TEXT NOT NULL,
                kind TEXT NOT NULL, action TEXT NOT NULL,
                reason TEXT NOT NULL, reviewer TEXT NOT NULL,
                purpose TEXT NOT NULL, quality_hash TEXT NOT NULL,
                payload TEXT NOT NULL, created_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS publications (
                purpose TEXT NOT NULL, version TEXT NOT NULL, sha256 TEXT NOT NULL,
                revision INTEGER NOT NULL, reviewer TEXT NOT NULL, reason TEXT NOT NULL,
                PRIMARY KEY (purpose, version)
            )""")

    @contextmanager
    def session(self, write=False):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def reports(self):
        return sorted(
            path.stem
            for path in confined(self.root, "quality_reports").glob("*.json")
            if COLLECTION_ID.fullmatch(path.stem)
        )

    def report(self, collection):
        if not COLLECTION_ID.fullmatch(collection):
            raise ValueError("Invalid collection ID")
        path = confined(self.root, "quality_reports", f"{collection}.json")
        if path.is_symlink():
            raise ValueError("Report must be a regular file")
        raw = path.read_bytes()
        return json.loads(raw), hashlib.sha256(raw).hexdigest()

    @contextmanager
    def publication_lock(self):
        with (self.reviews / ".publication.lock").open("a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    @staticmethod
    def revision(db):
        return db.execute("SELECT COALESCE(MAX(revision), 0) FROM audit").fetchone()[0]

    def actions(self, db, collection, purpose):
        return {
            (row["kind"], row["target"]): dict(row)
            for row in db.execute(
                "SELECT * FROM audit WHERE collection = ? AND purpose = ? ORDER BY revision",
                (collection, purpose),
            )
        }

    def restore(self, collection, revision, audit_revision, reviewer, purpose):
        with self.session() as db:
            row = db.execute(
                "SELECT * FROM audit WHERE collection = ? AND purpose = ? AND revision = ?",
                (collection, purpose, audit_revision),
            ).fetchone()
        if row is None:
            raise ValueError("Unknown review revision for this collection")
        return self.edit(
            collection,
            revision,
            reviewer,
            kind=row["kind"],
            target=row["target"],
            action=row["action"],
            reason=f"Restored revision {audit_revision}. {row['reason']}",
            payload=json.loads(row["payload"]),
            purpose=purpose,
        )

    @staticmethod
    def assert_revision(db, expected):
        if expected != Repository.revision(db):
            raise ValueError("Stale review revision. Refresh and retry.")

    @staticmethod
    def require_quality(status, reason):
        if status not in ("PASS", "REVIEW"):
            raise ValueError(f"Required quality checks block approval ({status})")
        if status == "REVIEW" and not reason.strip():
            raise ValueError("A review warning requires a reason")

    def edit(
        self,
        collection,
        revision,
        reviewer,
        *,
        kind,
        target,
        action,
        reason="",
        payload=None,
        purpose="research",
    ):
        if not reviewer.strip() or purpose not in ("research", "verification"):
            raise ValueError("A reviewer and purpose are required")
        payload = payload or {}
        with self.session(write=True) as db:
            self.assert_revision(db, revision)
            report, quality_hash = self.report(collection)
            scenes = {item["id"]: item for item in report["scenes"]}
            if action.startswith("approve"):
                verify(confined(self.root, "raw", collection), report["source_hash"])
            if kind == "episode":
                if target != report["episode_id"]:
                    raise ValueError("Episode is outside this collection")
            elif kind in ("scene", "tags"):
                if target not in scenes:
                    raise ValueError("Scene is outside this collection")
            elif kind == "anchor":
                if not any(str(row["anchor_us"]) == target for row in scenes):
                    raise ValueError("Unknown anchor")
            elif kind == "interval":
                start, stop = payload["start_us"], payload["end_us"]
                if (
                    not isinstance(start, int)
                    or not isinstance(stop, int)
                    or not 0 <= start <= stop
                    or target != f"{start}-{stop}"
                ):
                    raise ValueError("Invalid interval")
            else:
                raise ValueError("Unknown review scope")
            if action in ("approve", "approve_pass"):
                if report["policy_sha256"] != sha256(POLICY):
                    raise ValueError("Quality policy has changed. Run revalidation.")
                if kind == "scene" and action == "approve":
                    if report["episode_status"] not in ("PASS", "REVIEW"):
                        self.require_quality(report["episode_status"], reason)
                    self.require_quality(scenes[target]["status"], reason)
                elif kind == "episode":
                    self.require_quality(report["episode_status"], reason)
                else:
                    raise ValueError("Invalid approval scope")
            elif action not in {"exclude", "clear", "revalidate", "annotate"}:
                raise ValueError("Unknown review action")
            if kind == "tags" and action not in ("annotate", "clear"):
                raise ValueError("Unknown tag operation")

            def add(row_kind, row_target, row_action):
                db.execute(
                    "INSERT INTO audit VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        collection,
                        row_target,
                        row_kind,
                        row_action,
                        reason,
                        reviewer,
                        purpose,
                        quality_hash,
                        dumps(payload),
                        now(),
                    ),
                )

            add(kind, target, "approve" if action == "approve_pass" else action)
            if action == "approve_pass":
                decisions = self.actions(db, collection, purpose)
                for identity, row in scenes.items():
                    if row["status"] == "PASS" and not self.exclusion(
                        report, row, decisions
                    ):
                        add("scene", identity, "approve")
            return self.revision(db)

    @staticmethod
    def exclusion(report, row, decisions):
        scopes = [
            ("episode", report["episode_id"]),
            ("scene", row["id"]),
            ("anchor", str(row["anchor_us"])),
        ]
        for scope in scopes:
            if decisions.get(scope, {}).get("action") in ("exclude", "revalidate"):
                return f"{scope[0]} {decisions[scope]['action']}"
        for (kind, _), item in decisions.items():
            if kind == "interval" and item["action"] in ("exclude", "revalidate"):
                payload = json.loads(item["payload"])
                if payload["start_us"] <= row["anchor_us"] <= payload["end_us"]:
                    return "interval exclusion"
        return None

    def evaluate(self, db, collection, purpose):
        report, quality_hash = self.report(collection)
        decisions = self.actions(db, collection, purpose)
        episode = decisions.get(("episode", report["episode_id"]), {})
        for row in report["scenes"]:
            scene = decisions.get(("scene", row["id"]), {})
            reason = self.exclusion(report, row, decisions)
            if not reason and (
                report["episode_status"] not in ("PASS", "REVIEW")
                or row["status"] not in ("PASS", "REVIEW")
            ):
                reason = (
                    "future window unavailable"
                    if row["structural_exclusion"]
                    else "blocked by quality checks"
                )
            if not reason and any(
                entry.get("action") != "approve" for entry in (episode, scene)
            ):
                reason = "awaiting approval"
            if not reason and (
                report["policy_sha256"] != sha256(POLICY)
                or any(
                    entry["quality_hash"] != quality_hash for entry in (episode, scene)
                )
            ):
                reason = "approval requires revalidation"
            row["exclusion"] = reason
            row["eligible"] = reason is None
            row["review"] = scene or None
            edit = decisions.get(("tags", row["id"]), {})
            row["reviewed_tags"] = (
                json.loads(edit["payload"]) if edit.get("action") == "annotate" else {}
            )
        return report, quality_hash

    def selection(self, db, splits, purpose, optional_ids=None):
        requested = set(optional_ids) if optional_ids is not None else None
        source, included, excluded = {}, [], []
        groups = {}
        rigs = set()
        maps = {}
        for collection, split in sorted(splits.items()):
            if split not in ("train", "validation"):
                raise ValueError(f"Invalid split {split}")
            report, digest = self.evaluate(db, collection, purpose)
            if groups.setdefault(report["group"], split) != split:
                raise ValueError(
                    "Related episodes cannot be split across train and validation"
                )
            root = confined(self.root, "raw", collection)
            manifest = verify(root, report["source_hash"])
            # Perturbation is view specific. The rest of the sensor rig and Expert contract is shared.
            import yaml

            config = yaml.safe_load((root / "config.yaml").read_text())
            config.pop("perturbation", None)
            rigs.add(
                dumps(
                    [
                        manifest["lead_revision"],
                        manifest["py123d_revision"],
                        manifest["carla_version"],
                        config,
                    ]
                )
            )
            map_name = Path(manifest["map"]).name
            map_hash = manifest["files"][manifest["map"]]["sha256"]
            if maps.setdefault(map_name, map_hash) != map_hash:
                raise ValueError(f"Incompatible map versions for {map_name}")
            source[collection] = {
                "source_hash": report["source_hash"],
                "quality_hash": digest,
                "episode_id": report["episode_id"],
                "group": report["group"],
                "split": split,
                "lead_revision": manifest["lead_revision"],
                "py123d_revision": manifest["py123d_revision"],
                "map": manifest["map"],
                "files": manifest["files"],
            }
            for row in report["scenes"]:
                item = {key: row[key] for key in ("id", "log", "anchor_us", "view")}
                item.update(
                    collection=collection, episode_id=report["episode_id"], split=split
                )
                if row["eligible"] and (requested is None or row["id"] in requested):
                    included.append(item)
                else:
                    excluded.append(
                        {**item, "reason": row["exclusion"] or "omitted from selection"}
                    )
        if len(rigs) > 1:
            raise ValueError("Incompatible Expert configurations or sensor rigs")
        identifiers = {item["id"] for item in included}
        if len(identifiers) != len(included) or (
            requested is not None and identifiers != requested
        ):
            raise ValueError(
                "Explicit selection contains missing, duplicate or ineligible scenes"
            )
        if not any(row["split"] == "train" for row in included):
            raise ValueError("No approved training scene")
        return source, included, excluded

    def publish(
        self, splits, revision, reviewer, reason, purpose="research", optional_ids=None
    ):
        with self.publication_lock():
            return self._publish(
                splits, revision, reviewer, reason, purpose, optional_ids
            )

    def _publish(self, splits, revision, reviewer, reason, purpose, optional_ids):
        if (
            purpose not in ("research", "verification")
            or not reviewer.strip()
            or not reason.strip()
        ):
            raise ValueError("Publication requires an identity, reason and purpose")
        if optional_ids is not None and len(set(optional_ids)) != len(optional_ids):
            raise ValueError("Duplicate explicit scene IDs")
        with self.session(write=True) as db:
            self.assert_revision(db, revision)
            sources, included, excluded = self.selection(
                db, splits, purpose, optional_ids
            )
            versions = confined(
                self.root, "datasets" if purpose == "research" else "verification"
            )
            versions.mkdir(exist_ok=True)
            next_id = (
                max(
                    (
                        int(p.name[1:])
                        for p in versions.iterdir()
                        if VERSION.fullmatch(p.name)
                    ),
                    default=0,
                )
                + 1
            )
            version = f"v{next_id:04d}"
            draft = versions / f".{version}.{uuid4().hex}"
            draft.mkdir()
            archive = confined(self.root, "quality_archive")
            archive.mkdir(exist_ok=True)
            for collection, source in sources.items():
                digest = source["quality_hash"]
                destination = confined(archive, f"{digest}.json")
                raw_report = confined(
                    self.root, "quality_reports", f"{collection}.json"
                ).read_bytes()
                if hashlib.sha256(raw_report).hexdigest() != digest:
                    raise ValueError("Quality report changed during publication")
                if not destination.exists():
                    archived = archive / f".{digest}.{uuid4().hex}"
                    archived.write_bytes(raw_report)
                    archived.rename(destination)
                elif sha256(destination) != digest:
                    raise ValueError("Archived quality report differs from its hash")
            lists = {}
            for filename, rows in (
                (
                    "train_scenes.jsonl",
                    [row for row in included if row["split"] == "train"],
                ),
                (
                    "validation_scenes.jsonl",
                    [row for row in included if row["split"] == "validation"],
                ),
                ("excluded_scenes.jsonl", excluded),
            ):
                path = draft / filename
                path.write_text(
                    "".join(dumps(row) + "\n" for row in rows), encoding="utf-8"
                )
                lists[filename] = {"sha256": sha256(path), "rows": len(rows)}
            summary = {
                "included": len(included),
                "excluded": len(excluded),
                "split_counts": dict(
                    collections.Counter(row["split"] for row in included)
                ),
                "view_counts": dict(
                    collections.Counter(row["view"] for row in included)
                ),
            }
            write_json(draft / "summary.json", summary)
            policy = read_json(POLICY)
            write_json(
                draft / "manifest.json",
                {
                    "schema": 1,
                    "version": version,
                    "purpose": purpose,
                    "created_at": now(),
                    "reviewer": reviewer,
                    "reason": reason,
                    "review_revision": revision,
                    "sources": sources,
                    "lists": lists,
                    "summary": summary,
                    "policy_sha256": sha256(POLICY),
                    "quality_version": policy["quality_version"],
                    "taxonomy_version": policy["taxonomy_version"],
                },
            )
            digest = sha256(draft / "manifest.json")
            write_json(draft / "manifest.sha256.json", {"sha256": digest})
            final = versions / version
            draft.rename(final)
            db.execute(
                "INSERT INTO publications VALUES (?, ?, ?, ?, ?, ?)",
                (purpose, version, digest, revision, reviewer, reason),
            )
        if purpose == "research":
            self._set_current(version, digest)
        return {"version": version, "purpose": purpose, "sha256": digest, **summary}

    def set_current(self, version, expected_hash):
        with self.publication_lock():
            self._set_current(version, expected_hash)

    def _set_current(self, version, expected_hash):
        if not VERSION.fullmatch(version):
            raise ValueError("Malformed version")
        with self.session() as db:
            row = db.execute(
                "SELECT sha256 FROM publications WHERE purpose = 'research' AND version = ?",
                (version,),
            ).fetchone()
        if row is None or row["sha256"] != expected_hash:
            raise ValueError(
                "Current version must be a registered research publication"
            )
        path = confined(self.root, "datasets", version, "manifest.json")
        if sha256(path) != expected_hash:
            raise ValueError("Version hash mismatch")
        draft = self.root / f".current.{uuid4().hex}.json"
        write_json(draft, {"version": version, "sha256": expected_hash})
        os.replace(draft, confined(self.root, "current.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--verification", nargs="+", metavar="COLLECTION")
    parser.add_argument("--reason", default="")
    args = parser.parse_args()
    repo = Repository(args.root)
    if not args.verification:
        print("\n".join(repo.reports()))
        return
    from getpass import getuser

    reviewer = f"verification:{getuser()}"
    reason = args.reason.strip()
    if not reason:
        parser.error(
            "--verification requires --reason describing the observed quality evidence"
        )
    with repo.session() as db:
        revision = repo.revision(db)
    for collection in args.verification:
        result, _ = repo.report(collection)
        revision = repo.edit(
            collection,
            revision,
            reviewer,
            kind="episode",
            target=result["episode_id"],
            action="approve_pass",
            reason=reason,
            purpose="verification",
        )
    print(
        json.dumps(
            repo.publish(
                dict.fromkeys(args.verification, "train"),
                revision,
                reviewer,
                reason,
                "verification",
            )
        )
    )


if __name__ == "__main__":
    main()
