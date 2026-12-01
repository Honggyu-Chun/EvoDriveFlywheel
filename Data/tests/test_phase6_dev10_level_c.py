"""Negative cases for official Level C candidate references, without a CARLA result."""

from copy import deepcopy
import unittest

from phase6_dev10_level_c import check_link, check_world
from phase6_level_c_technical import canonical_event_source


class Dev10LevelCCandidateTests(unittest.TestCase):
    def setUp(self):
        self.clock = {"world_frame": 41, "simulation_time_us": 2100000, "route_time_us": 1000000}
        self.world = {**self.clock, "monotonic_time_ns": 50000, "ego_actor_id": 4,
                      "snapshot_phase": "world_tick_snapshot_before_current_tree_update", "behavior_phase": "post_tick_observation",
                      "ego_snapshot": {"pose": None},
                      "scenarios": [{"scenario_id": "scenario:1", "instance_id": "scenario:1/instance:1",
                                     "ego_actor_id": 4, "native_occurrence": None, "ego_exposed": None,
                                     "scenario_success": None, "actor_roster": [
                                         {"actor_id": 7, "snapshot": {"pose": {"frame": "carla_world"}}},
                                     ]}]}
        self.observation = {**self.clock, "monotonic_time_ns": 40000}
        self.event = {"event_id": "off:unit", "revision": 1, "event_type": "COLLISION_VEHICLE",
                      "criterion": "CollisionTest", "original_event_key": "unit", "native_event_id": None,
                      "actor_id": 7, "criterion_subject_id": 4}
        self.event.update({prefix + key: value for prefix in ("occurred_", "first_seen_", "") for key, value in self.clock.items()})
        self.event.update(monotonic_time_ns=50000, payload={"message": "테스트"})
        self.link = {**self.event, "original": canonical_event_source(self.event), "occurred": self.clock,
                     "first_seen": self.clock, "emitted_at": self.clock, "emitted_monotonic_time_ns": 50000,
                     "link_reason": None, "ego_actor_id": 4,
                     "scenario_id": "scenario:1", "instance_id": "scenario:1/instance:1"}

    def test_link_requires_same_frame_actor_and_unique_instance(self):
        state = check_world(self.world, self.observation)
        self.assertTrue(check_link(self.link, self.event, {41: state}))
        for frames in ({42: state}, {41: (state[0], state[1] * 2)}):
            with self.assertRaisesRegex(ValueError, "no unique same-frame"):
                check_link(self.link, self.event, frames)
        with self.assertRaisesRegex(ValueError, "canonical SHA"):
            check_link(self.link, {**self.event, "payload": {}}, {41: state})

    def test_missing_and_unknown_cannot_be_promoted(self):
        pending = {**self.link, "link_reason": "pending_observation"}
        with self.assertRaisesRegex(ValueError, "acquired an Instance"):
            check_link(pending, self.event, {})
        self.assertFalse(check_link({**pending, "scenario_id": None, "instance_id": None}, self.event, {}))
        forged = deepcopy(self.world)
        forged["scenarios"][0]["ego_exposed"] = True
        with self.assertRaisesRegex(ValueError, "cannot establish"):
            check_world(forged, self.observation)
        with self.assertRaisesRegex(ValueError, "disagrees with sealed observation"):
            check_world(self.world, {**self.observation, "route_time_us": 9})

    def test_cap_cannot_provide_confirmed_actor_ownership(self):
        capped = deepcopy(self.world)
        capped["scenarios"][0]["actor_inventory_reason"] = "scenario_actor_inventory_capped"
        self.assertEqual(check_world(capped, self.observation), (self.clock, []))


if __name__ == "__main__":
    unittest.main()
