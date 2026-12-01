"""Read the official log and seal it after the evaluator and writer close."""

from importlib import metadata
import json
from pathlib import Path
import sys

from raw import MANIFEST, inventory, read_json, write_json


def main(root):
    import pyarrow as pa
    import yaml
    from lead.common.image_decoders import decode_jpeg, decode_png
    from lead.config import load_lead_config, yaml_filtered
    from lead.log_reader.scene_loader import SceneLoader
    from py123d.common.io.camera.jpeg_camera_io import set_jpeg_decoder
    from py123d.common.io.camera.png_camera_io import set_png_decoder

    scenario = read_json(root / "scenario.json")
    py123d_rev = json.loads(
        metadata.distribution("py123d").read_text("direct_url.json")
    )["vcs_info"]["commit_id"]
    if py123d_rev != "4d20a6cfd50f7966647448084f6482c0b65effff":
        raise ValueError(f"Unexpected py123d revision {py123d_rev}")
    with (root / "events.jsonl").open(encoding="utf-8") as stream:
        events = [json.loads(line) for line in stream]
    if sum(event["event"] == "writer_closed" for event in events) != 1:
        raise ValueError("Writer close was not observed exactly once")
    results = list((root / "results").glob("*/*.json"))
    logs = list((root / "logs/normal_view").glob("*/*/sync.arrow"))
    maps = list((root / "maps/carla").glob("*.arrow"))
    if len(results) != 1 or len(logs) != 1 or len(maps) != 1:
        raise ValueError("Missing or ambiguous official result, log or map")
    with pa.memory_map(str(logs[0])) as handle:
        sync = pa.ipc.open_file(handle).read_all()
    if not sync.num_rows:
        raise ValueError("Empty sync table")
    with (root / "config.yaml").open("x", encoding="utf-8") as handle:
        yaml.safe_dump(
            yaml_filtered(load_lead_config().expert.to_dict()), handle, sort_keys=False
        )
    set_jpeg_decoder(decode_jpeg)
    set_png_decoder(decode_png)
    loader = SceneLoader(
        root, read_lidar_sweeps=False, read_radar_sweeps=False, past_tick_ages=(0,)
    )
    scene = loader.read(0, False)
    camera_shapes = [list(camera.image.shape) for camera in scene.cameras]
    if camera_shapes != [[384, 384, 3]] * 6:
        raise ValueError(f"Unexpected rig: {camera_shapes}")
    write_json(
        root / MANIFEST,
        {
            "schema": 1,
            "collection_id": scenario["collection_id"],
            "episode_id": scenario["episode_id"],
            "lead_revision": scenario["lead_revision"],
            "py123d_revision": py123d_rev,
            "carla_version": "0.9.16",
            "writer_closed": True,
            "first_scene_camera_shapes": camera_shapes,
            "normal_sync_rows": sync.num_rows,
            "normal_log": logs[0].parent.relative_to(root).as_posix(),
            "map": maps[0].relative_to(root).as_posix(),
            "result": results[0].relative_to(root).as_posix(),
            "files": inventory(root),
        },
    )
    print(
        f"Sealed {root.name} • {sync.num_rows} sync ticks • {len(loader)} camera anchors",
        flush=True,
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
