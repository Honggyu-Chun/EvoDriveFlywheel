"""Test the read-only Level C path with the pinned technical handoff."""

from copy import deepcopy
from io import BytesIO
import json
import tarfile
import unittest
from unittest.mock import patch

from phase6_level_c_technical import (
    ARCHIVE, MANAGER, SOURCE, digest, event_review, frame_review, read_handoff, read_scope, review_attempt, rows, technical,
)


@unittest.skipUnless((SOURCE / ARCHIVE).is_file() and (SOURCE / MANAGER).is_file(), "pinned technical handoff not available")
class LevelCTechnicalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manager, cls.payload = read_handoff(SOURCE)
        cls.attempts = {route: review_attempt(route, cls.manager["counts"][str(route)], cls.payload)
                        for route in (3255, 26405)}

    def test_attachment_requires_the_independent_hashes(self):
        with patch("phase6_level_c_technical.read_file", side_effect=[b"changed", self.payload[MANAGER]]):
            with self.assertRaisesRegex(ValueError, "handoff SHA mismatch"):
                read_handoff(SOURCE)

    def test_archive_path_is_not_extracted_or_admitted(self):
        scratch = BytesIO()
        with tarfile.open(fileobj=scratch, mode="w:gz") as archive:
            member = tarfile.TarInfo("../not-in-handoff")
            member.size = 1
            archive.addfile(member, BytesIO(b"x"))
        raw = scratch.getvalue()
        with patch("phase6_level_c_technical.ARCHIVE_SHA", digest(raw)), patch(
                "phase6_level_c_technical.read_file", side_effect=[raw, self.payload[MANAGER]]):
            with self.assertRaisesRegex(ValueError, "unexpected, duplicate or non-regular"):
                read_handoff(SOURCE)

    def test_actual_frame_counts_and_technical_scope(self):
        for route, count, event_count, motion in ((3255, 748, 140, 80), (26405, 404, 90, 40)):
            frames, events, report = self.attempts[route]
            self.assertEqual((len(frames), len(events), report["nonzero_actor_motion_after_observed_running_frames"]),
                             (count, event_count, motion))
            self.assertEqual(report["route_scores_only"], {"completion": 100, "driving_score": 100.0})
            for name in ("actual_exposure", "valid_exposure", "scenario_success", "scenario_failure",
                         "video_pts", "applied_policy", "independent_normal_reference"):
                self.assertIsNone(report[name], name)
            self.assertFalse(report["first_dev10_evaluation"])
            self.assertFalse(report["final_statistics_eligible"])
            self.assertFalse(report["upstream_seal_reverified"])

    def test_other_route_wave_three_and_sidecar_promotion_are_rejected(self):
        _, _, report = self.attempts[3255]
        _, _, other = self.attempts[26405]
        scope, wrong = report["scope"], other["scope"]
        read_scope(report, scope["evaluation_run_id"], scope["attempt_id"], report["upstream_seal_sha256"])
        with self.assertRaisesRegex(ValueError, "Run, Attempt or upstream seal"):
            read_scope(report, wrong["evaluation_run_id"], wrong["attempt_id"], other["upstream_seal_sha256"])
        with self.assertRaisesRegex(ValueError, "Run, Attempt or upstream seal"):
            read_scope(report, "164fcf53799c54e6b66c9f4c5859a633", "000001-840ae082e5154084a25f148eed33369d",
                       "a2671e8accad91310fe472b3a0b844d6f4049b1b507da13de7441a8e4c1051fb")
        row = rows(self.payload["3255-level-c-observations.jsonl"])[0]
        with self.assertRaisesRegex(ValueError, "scope or eligibility"):
            technical({**row, "final_statistics_eligible": True}, scope)

    def test_actual_clock_and_actor_identity_changes_are_rejected(self):
        src = next(row for row in rows(self.payload["3255-level-c-observations.jsonl"]) if row["kind"] == "world_sample")
        raw = rows(self.payload["3255-observations.jsonl"])[0]
        with self.assertRaisesRegex(ValueError, "observation clock"):
            frame_review({**src, "route_time_us": src["simulation_time_us"]}, raw, None)
        bad = deepcopy(src)
        bad["scenarios"][0]["actor_id"] = src["ego_actor_id"]
        with self.assertRaisesRegex(ValueError, "primary Actor"):
            frame_review(bad, raw, None)

    def test_observed_cutin_success_and_false_idle_winner(self):
        worlds = {row["world_frame"]: row for row in rows(self.payload["26405-level-c-observations.jsonl"])
                  if row["kind"] == "world_sample"}
        raw = {row["world_frame"]: row for row in rows(self.payload["26405-observations.jsonl"])}
        case = deepcopy(worlds[8452])
        self.assertEqual(frame_review(case, raw[8452], worlds[8451])["scenario"]["observed_cutin_branch"],
                         "observed_movement_sequence_success")
        case["scenarios"][0]["nodes"]["idle_30s"]["status"] = "SUCCESS"
        with self.assertRaisesRegex(ValueError, "cut-in branch"):
            frame_review(case, raw[8452], worlds[8451])

    def test_event_binding_requires_hash_clocks_and_null_scenario_links(self):
        frames, events, _ = self.attempts[3255]
        event = events[("off:criterion:6/event:22", 1)]
        raw, link = event["official_source_row"], event["sidecar_link"]
        last = frames[max(frames)]["clock"]
        self.assertIsNone(event["first_seen_observation"])
        self.assertEqual(event["occurrence"]["world_frame"], 8069)
        with self.assertRaisesRegex(ValueError, "canonical official event SHA"):
            event_review(link, {**raw, "payload": {}}, frames, last)
        with self.assertRaisesRegex(ValueError, "technical event clock mismatch"):
            event_review({**link, "first_seen": link["occurred"]}, raw, frames, last)
        with self.assertRaisesRegex(ValueError, "actor attribution"):
            event_review({**link, "scenario_id": "scenario:fake"}, raw, frames, last)
        arbitrary = {**raw, "world_frame": 8071, "first_seen_world_frame": 8071}
        canonical = json.dumps(arbitrary, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        same_wrong_link = {**link, "first_seen": {**link["first_seen"], "world_frame": 8071},
                           "emitted_at": {**link["emitted_at"], "world_frame": 8071},
                           "original": {**link["original"], "canonical_row_sha256": digest(canonical)}}
        with self.assertRaisesRegex(ValueError, "unrecorded technical event frame"):
            event_review(same_wrong_link, arbitrary, frames, last)


if __name__ == "__main__":
    unittest.main()
