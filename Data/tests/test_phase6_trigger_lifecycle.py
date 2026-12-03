"""Native Level B histories, including legacy indexes that retain the original bytes."""

import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from phase6_capture_index import (
    CAMERA_JOURNAL, compact, index_capture, read_camera_clips, read_camera_pack, read_event,
    read_timeline, read_videos, readable_index, recorded_signals,
)
from phase6_ingest import TRANSFER_ROOT
from phase6_timeseries import read_series
from phase6_trigger_lifecycle import INCONSISTENT, SIGNALS, invalid_risk_lifecycles

RISK, OTHER, OFFICIAL = "candidate:9:2000000", "candidate:19:2000000", "off:criterion:1/event:1"
SIGNAL_SOURCE = "carla_active_scenario_snapshot"
FLUSH_SOURCE = "route_observation_ended"


def clock(frame):
    return {"world_frame": frame, "simulation_time_us": frame * 50_000 + 10_000_000, "route_time_us": frame * 50_000}


def b(phase, frame, *, actor=9, event=RISK, reason=None):
    if phase == "ended" and reason is None:
        reason = "evidence_gap_or_inapplicable"
    source = {**clock(frame), "kind": FLUSH_SOURCE if reason == "route_ended_before_resolution" else SIGNAL_SOURCE}
    if source["kind"] == SIGNAL_SOURCE:
        source.update(applicable=True, gap_m=5)
    return {"event_id": event, "actor_id": actor, "phase": phase, "level": "B", "route_time_us": clock(frame)["route_time_us"],
            "onset_route_time_us": clock(40)["route_time_us"], "source": source,
            **({"reason": reason} if reason else {"ttc_s": 0.5})}


class TriggerLifecycleTests(unittest.TestCase):
    def test_accepts_partial_prefixes_and_legitimate_endings(self):
        candidate, detect = b("candidate", 40), b("detected", 46)
        recovery = b("recovery_candidate", 47)
        cases = [[candidate], [candidate, detect], [candidate, b("ended", 41, reason="persistence_not_met")],
                 [candidate, b("ended", 40, reason="actor_state_budget")],
                 [candidate, b("ended", 40, reason="route_ended_before_resolution")],
                 [candidate, detect, b("ended", 46, reason="route_ended_before_resolution")],
                 [candidate, detect, b("ended", 51, reason="route_ended_before_resolution")],
                 [candidate, detect, b("ended", 51)],
                 [candidate, detect, recovery, b("recovery_candidate", 48), b("ended", 59, reason="recovery_confirmed")]]
        for rows in cases:
            with self.subTest(rows=rows):
                self.assertEqual(invalid_risk_lifecycles(rows), set())

    def test_rejects_invalid_order_without_reordering(self):
        c, d, e = b("candidate", 40), b("detected", 46), b("ended", 49)
        cases = [[c, b("ended", 45), d], [c, b("recovery_candidate", 45), d, e],
                 [c, d, e, b("recovery_candidate", 50)], [c, d, b("recovery_candidate", 48), b("recovery_candidate", 47), e],
                 [c, d, b("ended", 49, reason="recovery_confirmed")], [c, d, b("detected", 48)], [d], [c, c]]
        for rows in cases:
            with self.subTest(rows=rows):
                self.assertEqual(invalid_risk_lifecycles(rows), {(RISK, 9)})

    def test_checks_all_clocks_and_preserves_concurrent_actor_histories(self):
        c, d = b("candidate", 40), b("detected", 46)
        other = [b("candidate", 40, actor=19, event=OTHER), b("detected", 46, actor=19, event=OTHER)]
        a = {"level": "A", "event_id": OFFICIAL, "actor_id": None, "phase": "detected"}
        for key in ("world_frame", "simulation_time_us", "route_time_us"):
            corrupted = {**d, "source": {**d["source"], key: c["source"][key]}}
            with self.subTest(key=key):
                self.assertEqual(invalid_risk_lifecycles([c, other[0], a, other[1], corrupted]), {(RISK, 9)})
        self.assertEqual(invalid_risk_lifecycles([c, other[0], a, other[1], d]), set())

    def test_checks_recorded_onset_source_and_terminal_reason(self):
        c, d, r = b("candidate", 40), b("detected", 46), b("recovery_candidate", 47)
        end = b("ended", 50)
        flush = b("ended", 50, reason="route_ended_before_resolution")
        cases = {
            "candidate_onset_before_clock": [{**c, "onset_route_time_us": 1_950_000}, d],
            "detected_onset_changed": [c, {**d, "onset_route_time_us": 1_950_000}],
            "recovery_onset_missing": [c, d, {k: value for k, value in r.items() if k != "onset_route_time_us"}],
            "ended_onset_changed": [c, d, {**end, "onset_route_time_us": 1_950_000}],
            "candidate_from_flush": [{**c, "source": {**c["source"], "kind": FLUSH_SOURCE}}, d],
            "detection_from_flush": [c, {**d, "source": {**d["source"], "kind": FLUSH_SOURCE}}],
            "recovery_with_wrong_source": [c, d, {**r, "source": {**r["source"], "kind": FLUSH_SOURCE}}],
            "evidence_gap_from_flush": [c, d, {**end, "source": {**end["source"], "kind": FLUSH_SOURCE}}],
            "route_end_from_active_snapshot": [c, d, {**flush, "source": {**flush["source"], "kind": SIGNAL_SOURCE}}],
            "route_end_reason_missing": [c, d, {**end, "reason": None}],
            "unknown_end_reason": [c, d, {**end, "reason": "unknown"}],
            "budget_on_a_later_tick": [c, b("ended", 41, reason="actor_state_budget")],
            "budget_after_detection": [c, d, b("ended", 46, reason="actor_state_budget")],
            "rejected_persistence_after_detection": [c, d, b("ended", 50, reason="persistence_not_met")],
        }
        for name, history in cases.items():
            with self.subTest(name=name):
                self.assertEqual(invalid_risk_lifecycles(history), {(RISK, 9)})

    def test_reads_past_old_count_cutoff_and_checks_late_contradictions(self):
        history = [b("candidate", 40), b("detected", 46)]
        history.extend(b("recovery_candidate", n) for n in range(47, 567, 2))
        history.append(b("ended", 575, reason="recovery_confirmed"))
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE events (event TEXT, kind TEXT, row TEXT)")
            db.executemany("INSERT INTO events VALUES (?, 'signal', ?)", ((RISK, compact(row)) for row in history))
            self.assertEqual(recorded_signals(db, RISK), (history, set()))
            db.execute("INSERT INTO events VALUES (?, 'signal', ?)", (RISK, compact(b("detected", 576))))
            self.assertEqual(recorded_signals(db, RISK), ([], {(RISK, 9)}))

    def test_retains_shared_journal_byte_budget_including_newlines(self):
        row = {**b("candidate", 40), "padding": ""}
        row["padding"] = "x" * (1024**2 - 1 - len(compact(row).encode()))
        with sqlite3.connect(":memory:") as db, patch("phase6_capture_index.JOURNAL_LIMIT_MIB", 1):
            db.execute("CREATE TABLE events (event TEXT, kind TEXT, row TEXT)")
            db.execute("INSERT INTO events VALUES (?, 'signal', ?)", (RISK, compact(row)))
            self.assertEqual(recorded_signals(db, RISK), ([row], set()))
            row["padding"] += "x"
            db.execute("UPDATE events SET row=?", (compact(row),))
            with self.assertRaisesRegex(OverflowError, "journal byte budget"):
                recorded_signals(db, RISK)

    def test_legacy_index_withholds_only_inconsistent_event_and_linked_media(self):
        with TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="risk-lifecycle-legacy-") as scratch:
            self.check_legacy_index(Path(scratch))

    def check_legacy_index(self, folder):
        bad, other = b("detected", 46), b("detected", 46, actor=19, event=OTHER)
        official_signal = {"event_id": OFFICIAL, "actor_id": None, "level": "A", "phase": "detected",
                           "route_time_us": clock(43)["route_time_us"], "source": clock(43)}
        signals = [b("candidate", 40), b("candidate", 40, actor=19, event=OTHER), official_signal, b("ended", 44), bad, other]
        frames = [{**clock(n), "observation_id": f"obs:{n}"} for n in range(40, 51)]
        clips = [{"event_id": row["event_id"], "actor_id": row["actor_id"], "signal": row,
                  "clip_id": key, "video": {"path": f"{key}.mkv"},
                  "pts": [{"pts": 0, **clock(46)}]} for key, row in (("bad", bad), ("valid", other))]
        camera = [{**row, "frames": [{"world_frame": 46, "bytes": 1, "sha256": "0" * 64}]} for row in clips]
        files = {"phase6/observations.jsonl": frames, SIGNALS: signals, "phase6-evidence/clips.jsonl": clips, CAMERA_JOURNAL: camera}
        for name, items in files.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(value) + "\n" for value in items))
        index = folder / "replay.sqlite"
        index_capture(folder, files, index)
        with readable_index(index) as db:
            suspect = read_event(db, RISK)
            self.assertEqual(suspect["risk_lifecycle_missing_reason"], INCONSISTENT)
            self.assertTrue(all(suspect[field] is None for field in ("signal", "first_signal", "video_id", "first_indexed_world_frame")))
            self.assertEqual(read_event(db, OTHER)["video_id"], "valid")
            self.assertEqual(read_event(db, OFFICIAL)["signal"], official_signal)
            self.assertEqual(read_videos(db, 0, 1)["videos"][0]["video_id"], "valid")
            self.assertEqual(read_videos(db, 1, 1)["total"], 1)
            self.assertIsNone(read_timeline(db, "bad"))
            self.assertEqual(read_timeline(db, "valid")["total"], 1)
            self.assertEqual(read_camera_clips(db, 0, 1)["camera_clips"][0]["clip_id"], "valid")
            self.assertIsNone(read_camera_pack(db, "bad", 46))
            self.assertEqual(read_camera_pack(db, "valid", 46)["world_frame"], 46)
            series = read_series(db, 40, 50, 0, 100, RISK)
            self.assertEqual(series["markers"], [])
            self.assertEqual(series["marker_status"]["failure_detection"], INCONSISTENT)
            self.assertEqual(series["samples"][6]["values"]["ttc"]["missing_reason"], INCONSISTENT)
            series_other = read_series(db, 40, 50, 0, 100, OTHER)
            self.assertEqual([row["type"] for row in series_other["markers"]], ["candidate", "failure_detection"])
            self.assertEqual(series_other["samples"][6]["values"]["ttc"]["value"], 0.5)
        self.assertEqual([json.loads(row) for row in (folder / SIGNALS).read_text().splitlines()], signals)
