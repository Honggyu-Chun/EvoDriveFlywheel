"""Verify the CARLA 0.9.16 API with one temporary vehicle and camera."""

import argparse
import json
from pathlib import Path
from queue import Empty, Queue

import carla


def world_settings(world):
    settings = world.get_settings()
    return {
        "synchronous_mode": settings.synchronous_mode,
        "fixed_delta_seconds": settings.fixed_delta_seconds,
        "no_rendering_mode": settings.no_rendering_mode,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=2000)
    parser.add_argument("--map", default="Town07")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    client = carla.Client("127.0.0.1", args.port)
    client.set_timeout(90.0)
    version = client.get_client_version()
    server_version = client.get_server_version()
    if version != "0.9.16" or server_version != version:
        raise RuntimeError(
            f"Expected matching CARLA 0.9.16, got {version}/{server_version}"
        )
    initial_world = client.get_world()
    if (
        initial_world.get_settings().synchronous_mode
        or initial_world.get_actors().filter("vehicle.*")
    ):
        raise RuntimeError("Smoke test needs an idle, dedicated CARLA server")
    maps = sorted(client.get_available_maps())
    if "Town13" not in {name.rsplit("/", 1)[-1] for name in maps}:
        raise RuntimeError("Additional Maps installation is missing Town13")
    report = {
        "client_version": version,
        "server_version": server_version,
        "available_maps": maps,
        "initial_world": initial_world.get_map().name,
        "initial_settings": world_settings(initial_world),
    }
    world = client.load_world(args.map)
    original = world.get_settings()
    actors = []
    frames = Queue()
    try:
        settings = world.get_settings()
        settings.synchronous_mode = True
        settings.fixed_delta_seconds = 0.05
        world.apply_settings(settings)
        report["test_world"] = world.get_map().name
        report["test_settings"] = world_settings(world)
        library = world.get_blueprint_library()
        vehicle = world.spawn_actor(
            library.find("vehicle.lincoln.mkz_2020"),
            world.get_map().get_spawn_points()[0],
        )
        actors.append(vehicle)
        rgb = library.find("sensor.camera.rgb")
        rgb.set_attribute("image_size_x", "384")
        rgb.set_attribute("image_size_y", "384")
        rgb.set_attribute("fov", "60")
        camera = world.spawn_actor(
            rgb, carla.Transform(carla.Location(x=0.25, z=2.25)), attach_to=vehicle
        )
        actors.append(camera)
        camera.listen(frames.put)
        tick_ids = [world.tick() for _ in range(12)]
        if not all(right == left + 1 for left, right in zip(tick_ids, tick_ids[1:])):
            raise RuntimeError("Unexpected gaps in dedicated CARLA world ticks")
        try:
            image = frames.get(timeout=15)
        except Empty as exc:
            raise RuntimeError("CARLA camera did not deliver data") from exc
        if not (
            image.width == image.height == 384 and len(image.raw_data) == 384 * 384 * 4
        ):
            raise RuntimeError("Unexpected CARLA BGRA image shape")
        report["tick_ids"] = tick_ids
        report["vehicle_id"] = vehicle.id
        report["camera"] = {
            "frame": image.frame,
            "width": image.width,
            "height": image.height,
            "fov_deg": image.fov,
            "bgra_bytes": len(image.raw_data),
        }
    finally:
        try:
            for actor in reversed(actors):
                if isinstance(actor, carla.Sensor):
                    actor.stop()
                actor.destroy()
            world.tick()
        finally:
            world.apply_settings(original)
    world.wait_for_tick(10.0)
    report["restored_settings"] = world_settings(world)
    active_ids = {actor.id for actor in world.get_actors()}
    report["temporary_actors_remaining"] = [a.id for a in actors if a.id in active_ids]
    if report["temporary_actors_remaining"]:
        raise RuntimeError("Smoke-test actor cleanup did not finish")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
