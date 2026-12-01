"""Run a pinned official LEAD Expert route into a new collection."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from uuid import uuid4
from xml.etree import ElementTree

from raw import sha256, write_json

ROOT = Path(__file__).resolve().parents[1]
LEAD = ROOT / "TFv6/lead"
ROUTES = LEAD / "src/lead/routes/data_routes"
REQUIRED_LEAD = "3764f79698922896638638df8062f2e064034610"


def evaluator():
    from lead.common import env

    env.DOTENV_PATH = Path(os.environ["EVO_EXPERT_DOTENV"])
    runpy.run_module("lead", run_name="__main__")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "route", help="Route XML relative to the official LEAD data routes"
    )
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--port", type=int, default=2000)
    parser.add_argument("--tm-port", type=int, default=8000)
    parser.add_argument("--perturb", action="store_true")
    parser.add_argument(
        "--rain", type=float, help="Override official precipitation from 0 to 100"
    )
    args = parser.parse_args()
    candidate = ROUTES / args.route
    route = (candidate if candidate.exists() else ROUTES / "lead" / args.route).resolve(
        strict=True
    )
    route.relative_to(ROUTES)
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=LEAD, text=True
    ).strip()
    if revision != REQUIRED_LEAD:
        raise ValueError(f"Unexpected LEAD revision {revision}")
    relative_route = route.relative_to(LEAD).as_posix()
    if (
        subprocess.check_output(
            ["git", "show", f"{revision}:{relative_route}"], cwd=LEAD
        )
        != route.read_bytes()
    ):
        raise ValueError("Collection route differs from the pinned official XML")
    tree = ElementTree.parse(route)
    routes = tree.getroot().findall("route")
    if len(routes) != 1 or routes[0].get("id") in {"27529", "25975"}:
        raise ValueError(
            "Expected one official collection route outside the evaluation split"
        )
    config = routes[0]
    collection_id = uuid4().hex
    data = ROOT / "CARLA/data" / collection_id
    run = ROOT / "CARLA/runs/phase5" / collection_id
    data.mkdir(parents=True)
    run.mkdir(parents=True)
    executed_route = route
    variation = None
    if args.rain is not None:
        weather_nodes = config.findall("./weathers/weather")
        if not 0 <= args.rain <= 100 or not weather_nodes:
            parser.error(
                "--rain requires a value from 0 to 100 and an official weather segment"
            )
        variation = {"precipitation": args.rain}
        for node in weather_nodes:
            node.set("precipitation", str(args.rain))
        executed_route = run / route.parent.name / route.name
        executed_route.parent.mkdir()
        tree.write(executed_route, encoding="utf-8", xml_declaration=True)
        shutil.copyfile(route, data / "route-original.xml")
    spec = {
        "collection_id": collection_id,
        "episode_id": collection_id,
        "scenario_instance_id": f"{collection_id}:0",
        "route_path": relative_route,
        "route_sha256": sha256(route),
        "executed_route_sha256": sha256(executed_route),
        "variation": variation,
        "route_id": config.get("id"),
        "town": config.get("town"),
        "waypoints": [node.attrib for node in config.findall("./waypoints/position")],
        "weather": [node.attrib for node in config.findall("./weathers/weather")],
        "ignored_weather_elements": [
            node.tag for node in config.findall("./weathers/*") if node.tag != "weather"
        ],
        "scenarios": [
            ElementTree.tostring(node, encoding="unicode").strip()
            for node in config.findall("./scenarios/scenario")
        ],
        "traffic_manager_seed": args.seed,
        "lead_revision": revision,
        "perturbated": args.perturb,
        "sensors": {
            "cameras": 6,
            "lidars": 2,
            "radars": 4,
            "gt_hz": 20,
            "camera_hz": 4,
        },
    }
    write_json(data / "scenario.json", spec)
    shutil.copyfile(executed_route, data / "route.xml")
    private_env = run / "env"
    carla_root = ROOT / "CARLA/sim"
    private_env.write_text(
        f"CARLA_ROOT={carla_root}\nPY123D_DATA_ROOT={data}\n", encoding="utf-8"
    )
    config_overrides = " ".join(
        (
            "expert.data_collection.shuffle_weather=false",
            "expert.data_collection.data_save_freq=5",
            "expert.data_collection.save_sensors=true",
            "expert.data_collection.eval_expert=false",
            f"expert.perturbation.perturbate_sensors={str(args.perturb).lower()}",
        )
    )
    libjpeg = ROOT / "TFv6/phase2-local/libjpeg/opt/libjpeg-turbo/lib64"
    subprocess_env = dict(
        os.environ,
        PY123D_DATA_ROOT=str(data),
        LEAD_CONFIG=config_overrides,
        EVO_EXPERT_DOTENV=str(private_env),
        EVO_EXPERT_EVENTS=str(data / "events.jsonl"),
        PYTHONPATH=str(Path(__file__).parent / "probe"),
        NUMBA_NUM_THREADS="4",
        LD_LIBRARY_PATH=f"{libjpeg}:{os.environ.get('LD_LIBRARY_PATH', '')}".rstrip(
            ":"
        ),
    )
    print(f"Collection {collection_id} • {args.route} • seed {args.seed}", flush=True)
    subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--worker",
            "--expert",
            "--routes",
            str(executed_route),
            "--port",
            str(args.port),
            "--traffic-manager-port",
            str(args.tm_port),
            "--traffic-manager-seed",
            str(args.seed),
            "--output-dir",
            str(run / "official"),
        ],
        cwd=LEAD,
        env=subprocess_env,
        check=True,
    )
    subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("finalize.py").resolve()),
            str(data),
        ],
        cwd=LEAD,
        env=subprocess_env,
        check=True,
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        del sys.argv[1]
        evaluator()
    else:
        main()
