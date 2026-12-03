"""Verify descriptive reference projection without touching a real researcher ledger."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from phase6_frozen_sim import dev10_plan
from phase6_independent_reference import BURDEN_INTERACTIONS, BURDEN_SCHEMA, REFERENCE_ROOT, ReferenceLedger
from phase6_native_capture import DEV10_STORE
from phase6_reference_handoff import RESEARCH_SCOPE, Target, research_ledger, research_report, selected_histories, summarize_burden, target_summary
from phase6_reference_media import reference_media

REVIEWER = "selected-private-fixture-reviewer"
PRIVATE_NOTE = "selected-private-fixture-note"
PRIVATE_ACTOR = "free-form-private-fixture-label"
TECH = REFERENCE_ROOT / "technical"


def media_fixture():
    def frame(world, pts, missing=()):
        return {"world_frame": world, "pts_us": pts, "simulation_time_us": 1_700_000 + pts,
                "route_time_us": 200_000 + pts, "observation_id": f"obs:{world}", "missing_cameras": list(missing)}

    frames = [
        frame(1, 0), frame(6, 250_000, ["rgb_6"]), frame(11, 500_000, [f"rgb_{i}" for i in range(1, 7)]),
        frame(16, 750_000), frame(26, 1_250_000),
    ]
    return reference_media(None, "d" * 64, "complete", frames)


def target(route, media=None, seal="1" * 64):
    return Target({"evaluation_batch_id":"fixture-batch","evaluation_run_id":f"fixture-run-{route}",
                   "attempt_id":f"fixture-attempt-{route}","route_id":route}, seal, media or media_fixture())


def point(frame):
    return {key: frame[key] for key in ("pts_us","world_frame","observation_id")}


def draft(start, end=None, *, event_type="near_miss", actor_id=None):
    return {"start":point(start),"end":point(end or start),"evidence":point(start),
            "event_type":event_type,"worth_reviewing":"yes","official_failure":"unconfirmed",
            "actor":PRIVATE_ACTOR,"actor_id":actor_id,"deferred":True,"note":PRIVATE_NOTE}


def append(ledger, item, revision, action, reviewer=REVIEWER, **values):
    body = {"action":action,"expected_revision":revision,"operation_id":uuid4().hex,
            "manifest_sha256":item.seal_sha,"media_sha256":item.media.sha256,**values}
    updated,created = ledger.append((reviewer,*item.key),item.scope,item.media,body)
    assert created
    return updated


class TechnicalHandoffTests(unittest.TestCase):
    def setUp(self):
        TECH.mkdir(mode=0o700,parents=True,exist_ok=True)
        scratch = TemporaryDirectory(dir=TECH,prefix="descriptive-handoff-")
        self.addCleanup(scratch.cleanup)
        self.ledger = ReferenceLedger(Path(scratch.name),technical=True)
        self.first, self.second = target(1), target(2)

    def summarize(self, item, history):
        return target_summary(item,history,REVIEWER,self.ledger.kind)

    def test_no_file_is_unknown_and_actual_empty_completion_is_explicit(self):
        exists, history = selected_histories(self.ledger,REVIEWER,[self.first])
        self.assertEqual(exists,"absent")
        unseen = self.summarize(self.first,history[self.first.key])
        self.assertEqual(unseen["status"],"not_started")
        self.assertIsNone(unseen["observation_count"])
        self.assertIsNone(unseen["completion_result"])
        self.assertIsNone(unseen["completed_sample_count"])
        self.assertFalse(self.ledger.path.exists())
        append(self.ledger,self.first,0,"complete",result="no_observations",confirmed_coverage=True)
        digest = sha256(self.ledger.path.read_bytes()).hexdigest()
        exists, history = selected_histories(self.ledger,REVIEWER,[self.first])
        done = self.summarize(self.first,history[self.first.key])
        self.assertEqual(exists,"present")
        self.assertEqual((done["status"],done["completion_result"],done["observation_count"]),("complete","no_observations",0))
        self.assertEqual(done["completed_sample_count"],4)
        self.assertEqual(done["completed_spans"],done["visible_spans"])
        self.assertEqual([(r["first_sample"]["pts_us"],r["last_sample"]["pts_us"],r["sample_count"])
                          for r in done["completed_spans"]],[(0,250_000,2),(750_000,750_000,1),(1_250_000,1_250_000,1)])
        self.assertEqual(done["presentation_sample_count"],5)
        self.assertEqual(done["visible_spans"][0]["samples_with_missing_cameras"],1)
        self.assertEqual(sha256(self.ledger.path.read_bytes()).hexdigest(),digest)

    def test_reopen_invalidates_coverage_and_keeps_observed_anchors_and_safe_counts(self):
        original = append(self.ledger,self.first,0,"observe",observation_id=None,
                          observation=draft(self.first.media.frames[0],self.first.media.frames[1]))
        append(self.ledger,self.first,1,"complete",result="with_observations",confirmed_coverage=True)
        append(self.ledger,self.first,2,"reopen")
        identity = next(iter(original["observations"]))
        append(self.ledger,self.first,3,"observe",observation_id=identity,
               observation=draft(self.first.media.frames[-1],event_type="yield",actor_id=None))
        append(self.ledger,self.first,0,"complete",reviewer="other-reviewer",result="no_observations",confirmed_coverage=True)
        _, histories = selected_histories(self.ledger,REVIEWER,[self.first,self.second])
        row = self.summarize(self.first,histories[self.first.key])
        self.assertEqual((row["status"],row["saved_revision_count"],row["completed_spans"]),("in_progress",4,[]))
        self.assertEqual(row["invalidated_completions"],[{"completion_revision":2,"reopened_at_revision":3,"completion_result":"with_observations"}])
        self.assertEqual(row["observation_types"],{"yield":1})
        self.assertEqual(row["unconfirmed_actor_count"],1)
        self.assertEqual(row["deferred_count"],1)
        event, = row["observations"]
        self.assertEqual(event["evidence"],{"world_frame":26,"pts_us":1_250_000,"observation_id":"obs:26",
                                             "simulation_time_us":2_950_000,"route_time_us":1_450_000})
        self.assertIsNone(event["actor_id"])
        raw = json.dumps(row)
        self.assertFalse(any(value in raw for value in (REVIEWER,PRIVATE_NOTE,PRIVATE_ACTOR,identity)))
        self.assertFalse(row["v1_export"]["serializable"])
        self.assertIn("technical_reference",row["v1_export"]["reasons"])
        self.assertEqual(histories[self.second.key],[])
        append(self.ledger,self.first,4,"complete",result="with_observations",confirmed_coverage=True)
        _, latest = selected_histories(self.ledger,REVIEWER,[self.first])
        self.assertEqual(self.summarize(self.first,latest[self.first.key])["completion_result"],"with_observations")

    def test_invalid_scope_media_and_anchor_or_completion_are_rejected(self):
        append(self.ledger,self.first,0,"observe",observation_id=None,observation=draft(self.first.media.frames[0]))
        entries = append(self.ledger,self.first,1,"complete",result="with_observations",confirmed_coverage=True)["history"]
        for key,wrong in (("media_sha256","9"*64),("manifest_sha256","9"*64),("route_id",3),("record_scope",RESEARCH_SCOPE)):
            forged = deepcopy(entries)
            forged[0][key] = wrong
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.summarize(self.first,forged)
        for field,wrong in (("world_frame",200),("route_time_us",9),("pts_us",50),("observation_id","forged-obs")):
            forged = deepcopy(entries)
            forged[0]["observation"]["evidence"][field] = wrong
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.summarize(self.first,forged)
        forged = deepcopy(entries)
        forged[-1]["completion"]["coverage"][-1]["end"]["pts_us"] += 250_000
        with self.assertRaises(ValueError):
            self.summarize(self.first,forged)
        forged = deepcopy(entries)
        forged[0]["observation"]["end"] = self.first.media.frames[-1]
        with self.assertRaisesRegex(ValueError,"가시 구간"):
            self.summarize(self.first,forged)

    def test_cross_source_rows_and_technical_ledger_at_research_entry_are_rejected(self):
        with patch("phase6_reference_handoff.ReferenceLedger",return_value=self.ledger):
            with self.assertRaisesRegex(ValueError,"공식 연구 판독 원장"):
                research_ledger()
        other = target(1,seal="2"*64)
        append(self.ledger,other,0,"complete",result="no_observations",confirmed_coverage=True)
        with self.assertRaisesRegex(ValueError,"봉인 범위"):
            selected_histories(self.ledger,REVIEWER,[self.first])

    def test_only_measured_saved_revisions_contribute_to_burden(self):
        def measure(ms, **counts):
            return {"schema": BURDEN_SCHEMA, "foreground_ms": ms,
                    "interactions": dict.fromkeys(BURDEN_INTERACTIONS, 0) | counts}

        append(self.ledger, self.first, 0, "complete", result="no_observations", confirmed_coverage=True)
        append(self.ledger, self.first, 1, "reopen", review_burden=measure(1234, play=1, seek=2))
        append(self.ledger, self.first, 2, "complete", result="no_observations", confirmed_coverage=True,
               review_burden=measure(766, frame_select=1))
        append(self.ledger, self.second, 0, "complete", result="no_observations", confirmed_coverage=True)
        _, histories = selected_histories(self.ledger, REVIEWER, [self.first, self.second])
        first_history = histories[self.first.key]
        first = self.summarize(self.first, first_history)
        second = self.summarize(self.second, histories[self.second.key])
        self.assertEqual((first["review_duration_seconds"], first["interaction_count"]), (2.0, 6))
        self.assertEqual(first["review_burden"]["status"], "saved_segments_only")
        self.assertEqual(first["review_burden"]["record_scope"], "synthetic_test")
        self.assertEqual(first["review_burden"]["unmeasured_saved_revisions"], 1)
        self.assertEqual(first["review_burden"]["interaction_types"]["complete"], 1)
        self.assertEqual(first["review_burden"]["interaction_types"]["reopen"], 1)
        self.assertFalse(first["review_burden"]["includes_unsaved_segments"])
        self.assertIsNone(second["review_duration_seconds"])
        self.assertIsNone(second["interaction_count"])
        self.assertEqual(second["review_burden"]["status"], "unmeasured")
        total = summarize_burden(histories.values(), "synthetic_test")
        self.assertEqual((total["review_duration_seconds"], total["interaction_count"]), (2.0, 6))
        support = total["review_burden"]
        self.assertEqual((support["measured_routes"], support["routes_with_saved_revisions"]), (1, 2))
        self.assertEqual((support["measured_revisions"], support["saved_revisions"]), (2, 4))
        duplicate = deepcopy(first_history)
        duplicate[2]["operation_id"] = duplicate[1]["operation_id"]
        with self.assertRaisesRegex(ValueError, "중복"):
            self.summarize(self.first, duplicate)
        corrupt = deepcopy(first_history)
        corrupt[1]["review_burden"]["foreground_ms"] = -1
        with self.assertRaisesRegex(ValueError, "전경 시간"):
            self.summarize(self.first, corrupt)

    def test_selected_reviewer_read_uses_one_transaction_snapshot(self):
        append(self.ledger,self.first,0,"complete",result="no_observations",confirmed_coverage=True)
        with closing(sqlite3.connect(self.ledger.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
        reader = ReferenceLedger(self.ledger.path.parent,technical=True)
        connection = reader.connect()

        class ReadProbe:
            def __enter__(inner):
                inner.db = connection.__enter__()
                return inner

            def __exit__(inner,*args):
                return connection.__exit__(*args)

            def execute(inner,sql,*args):
                result = inner.db.execute(sql,*args)
                if "sqlite_master" in sql:
                    append(self.ledger,self.second,0,"complete",result="no_observations",confirmed_coverage=True)
                return result

        with patch.object(reader,"connect",return_value=ReadProbe()):
            _, old = selected_histories(reader,REVIEWER,[self.first,self.second])
        self.assertEqual(len(old[self.first.key]),1)
        self.assertEqual(old[self.second.key],[])
        _, latest = selected_histories(self.ledger,REVIEWER,[self.first,self.second])
        self.assertEqual(len(latest[self.second.key]),1)


@unittest.skipUnless(os.environ.get("EVO_TEST_INDEPENDENT_REAL") == "1", "requires the isolated official Dev10 copy")
class RealDev10HandoffTests(unittest.TestCase):
    def test_empty_isolated_ledger_exports_ten_verified_planned_targets(self):
        files = sorted(DEV10_STORE.glob("sealed/*/*/data-capture-receipt.json")) + sorted(
            DEV10_STORE.glob("sealed/*/*/bundle/manifest.json"))
        before = {path:sha256(path.read_bytes()).hexdigest() for path in files}
        self.assertEqual(len(before),20)
        ledger = REFERENCE_ROOT / "research/human-reference.sqlite3"
        self.assertFalse(ledger.exists())
        report = research_report(REVIEWER)
        self.assertEqual(report["ledger_state"],"absent")
        self.assertEqual(report["route_counts"],{"not_started":10,"in_progress":0,"complete":0})
        self.assertEqual(report["completed_without_observations"],0)
        self.assertEqual([row["route_id"] for row in report["routes"]],dev10_plan()["route_ids"])
        self.assertIsNone(report["review_duration_seconds"])
        self.assertIsNone(report["interaction_count"])
        self.assertEqual(report["review_burden"]["measured_revisions"], 0)
        self.assertEqual(report["review_burden"]["measured_routes"], 0)
        self.assertFalse(report["confirmatory_eligible"])
        self.assertNotIn(REVIEWER,json.dumps(report))
        for item in report["routes"]:
            self.assertEqual(len(item["video_sha256"]),64)
            self.assertGreater(item["visible_sample_count"],0)
            self.assertIsNone(item["observation_count"])
            self.assertIsNone(item["completion_result"])
            self.assertEqual(item["completed_spans"],[])
            self.assertFalse(item["v1_export"]["serializable"])
            self.assertIn("no_pre_attempt_matching_policy",item["v1_export"]["reasons"])
        self.assertEqual({row["route_id"]:row["video_state"] for row in report["routes"] if row["video_state"]!="complete"},
                         {2091:"partial",17569:"preserved_partial",25378:"preserved_partial"})
        self.assertFalse(ledger.exists())
        self.assertEqual({path:sha256(path.read_bytes()).hexdigest() for path in files},before)


if __name__ == "__main__":
    unittest.main()
