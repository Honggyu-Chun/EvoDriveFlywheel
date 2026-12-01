"""Observe CARLA snapshots and ScenarioRunner without changing agent control."""

import json
from time import perf_counter


def xyz(value):
    return [value.x, value.y, value.z]


def install(path):
    from leaderboard.scenarios.scenario_manager_local import ScenarioManager
    from py_trees.blackboard import Blackboard
    from srunner.scenariomanager.carla_data_provider import CarlaDataProvider
    from srunner.scenarios.background_activity import BackgroundBehavior

    original_load = ScenarioManager.load_scenario
    original_tick = ScenarioManager._tick_scenario
    original_run = ScenarioManager.run_scenario
    stop_front = BackgroundBehavior._stop_road_front_vehicles

    def record(handle, entry):
        handle.write(json.dumps(entry, allow_nan=False, separators=(",", ":")) + "\n")

    def load(self, scenario, agent, *args, **kwargs):
        result = original_load(self, scenario, agent, *args, **kwargs)
        self.evo_agent = agent
        self.evo_previous_frame = None
        self.evo_sensor_frames = {}
        self.evo_town = CarlaDataProvider.get_world().get_map().name.split("/")[-1]
        step = agent.run_step
        destroy = agent.destroy

        def run_step(input_data, *step_args, **step_kwargs):
            self.evo_sensor_frames = {
                key: int(value[0]) for key, value in input_data.items()
            }
            return step(input_data, *step_args, **step_kwargs)

        def close(*close_args, **close_kwargs):
            start = perf_counter()
            result = destroy(*close_args, **close_kwargs)
            with path.open("a", encoding="utf-8") as handle:
                record(
                    handle,
                    {"event": "writer_closed", "wall_seconds": perf_counter() - start},
                )
            return result

        agent.run_step = run_step
        agent.destroy = close
        return result

    def run(self):
        with path.open("x", encoding="utf-8", buffering=1) as handle:
            self.evo_events = handle
            original_run(self)
            record(
                handle,
                {
                    "event": "route_tree_stopped",
                    "status": self.scenario_tree.status.name,
                },
            )

    def stop(self):
        result = stop_front(self)
        self.evo_stopped_ids = {actor.id for actor in self._scenario_stopped_actors}
        return result

    def tick(self):
        original_tick(self)
        world = CarlaDataProvider.get_world()
        snapshot = world.get_snapshot()
        if snapshot.frame == self.evo_previous_frame:
            return
        self.evo_previous_frame = snapshot.frame
        timestamp = snapshot.timestamp
        ego = snapshot.find(self.ego_vehicles[0].id)
        if ego is None:
            return
        trans = ego.get_transform()
        weather = world.get_weather()
        position = trans.location
        waypoint = CarlaDataProvider.get_map().get_waypoint(position)
        board = Blackboard()
        scenarios = []
        for scenario in list(self.scenario.list_scenarios):
            actors = []
            for actor in list(scenario.other_actors):
                if actor is None:
                    continue
                sample = snapshot.find(actor.id)
                row = {
                    "id": actor.id,
                    "type": actor.type_id,
                    "present": sample is not None,
                }
                if sample is not None:
                    row.update(
                        position=xyz(sample.get_transform().location),
                        velocity=xyz(sample.get_velocity()),
                    )
                actors.append(row)
            key = scenario.config.route_var_name
            scenarios.append(
                {
                    "key": key,
                    "type": scenario.config.type,
                    "name": scenario.config.name,
                    "active": board.get(key),
                    "actors": actors,
                }
            )
        leads = []
        for node in self.scenario_tree.iterate():
            for actor_id in getattr(node, "evo_stopped_ids", ()):
                actor = snapshot.find(actor_id)
                if actor is not None:
                    location = actor.get_transform().location
                    lane = CarlaDataProvider.get_map().get_waypoint(location)
                    leads.append(
                        {
                            "id": actor_id,
                            "position": xyz(location),
                            "velocity": xyz(actor.get_velocity()),
                            "road_id": lane.road_id,
                            "lane_id": lane.lane_id,
                        }
                    )
        record(
            self.evo_events,
            {
                "event": "tick",
                "frame": snapshot.frame,
                "town": self.evo_town,
                "world_seconds": timestamp.elapsed_seconds,
                "delta_seconds": timestamp.delta_seconds,
                "expert_step": getattr(self.evo_agent, "step", None),
                "sensor_frames": self.evo_sensor_frames,
                "ego": {
                    "position": xyz(trans.location),
                    "yaw": trans.rotation.yaw,
                    "velocity": xyz(ego.get_velocity()),
                    "acceleration": xyz(ego.get_acceleration()),
                    "road_id": waypoint.road_id,
                    "lane_id": waypoint.lane_id,
                    "junction": waypoint.is_junction,
                },
                "stopped_leads": leads,
                "weather": {
                    key: getattr(weather, key)
                    for key in (
                        "precipitation",
                        "wetness",
                        "cloudiness",
                        "sun_altitude_angle",
                        "fog_density",
                    )
                },
                "scenarios": scenarios,
            },
        )

    ScenarioManager.load_scenario = load
    ScenarioManager.run_scenario = run
    ScenarioManager._tick_scenario = tick
    BackgroundBehavior._stop_road_front_vehicles = stop
