"""Run one official Bench2Drive route with TFv6 seed 0 and local performance logs.

Start the dedicated CARLA server first. Each invocation creates a new run directory.
"""

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
from time import perf_counter

import numpy as np
import psutil
from lead.common.env import read_dotenv

ROOT = Path(__file__).resolve().parents[2]
LEAD = ROOT / "TFv6/lead"
DEFAULT_RUNS = ROOT / "CARLA/runs"
CHECKPOINT = ROOT / "TFv6/checkpoints/visiononly_resnet34_v1.5.1/seed0"
GPU_FIELDS = (
    "memory.used",
    "utilization.gpu",
    "utilization.memory",
    "temperature.gpu",
)
TIMING_FIELDS = (
    "agent_ms",
    "tick_input_ms",
    "scene_ms",
    "features_ms",
    "batch_device_ms",
    "forward_gpu_ms",
    "forward_submit_ms",
    "control_ms",
    "visualization_ms",
)


def distribution(values):
    values = list(values)
    if not values:
        return None
    return {
        "n": len(values),
        "mean": float(np.mean(values)),
        "max": max(values),
        **dict(
            zip(("p50", "p95", "p99"), np.percentile(values, (50, 95, 99)).tolist())
        ),
    }


def read_json(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def process_gpu(path, pids, planned):
    if not planned:
        return {}
    first = math.floor(planned[0]["epoch_s"])
    last = math.ceil(planned[-1]["epoch_s"])
    samples = {name: [] for name, pid in pids.items() if pid is not None}
    names = {str(pid): name for name, pid in pids.items() if pid is not None}
    for line in path.read_text().splitlines():
        fields = line.split()
        if len(fields) < 14 or fields[3] not in names:
            continue
        epoch = datetime.strptime(" ".join(fields[:2]), "%Y%m%d %H:%M:%S").timestamp()
        if first <= epoch <= last:
            samples[names[fields[3]]].append(fields)
    return {
        name: {
            "framebuffer_mib": distribution(
                float(row[11]) for row in rows if row[11].isdigit()
            ),
            "sm_utilization_pct": distribution(
                float(row[5]) for row in rows if row[5].isdigit()
            ),
        }
        for name, rows in samples.items()
    }


def summarize(path, returncode, cli_wall_s, server_pid):
    trace = read_json(path / "ticks.json")
    ticks = trace.get("ticks", [])
    planned = [row for row in ticks if "forward_submit_ms" in row]
    aligned = [
        row for row in planned if row["camera_frame_min"] == row["camera_frame_max"]
    ]
    unique = {row["camera_frame_min"]: row for row in aligned}
    wall = (
        planned[-1]["start_wall_s"] - planned[0]["start_wall_s"]
        if len(planned) > 1
        else 0.0
    )
    gaps = (
        (right["start_wall_s"] - left["start_wall_s"]) * 1000
        for left, right in zip(planned, planned[1:])
    )
    performance = {
        field: distribution(row[field] for row in planned if field in row)
        for field in TIMING_FIELDS
    }
    official = read_json(path / "evaluation/checkpoint_endpoint.json")
    records = official.get("_checkpoint", {}).get("records", [])
    hardware = [
        json.loads(line) for line in (path / "hardware.jsonl").read_text().splitlines()
    ]
    active = [
        h
        for h in hardware
        if planned
        and planned[0]["start_wall_s"]
        <= h["monotonic_s"]
        <= planned[-1]["start_wall_s"] + planned[-1]["agent_ms"] / 1000
    ]
    output = {
        "cli_returncode": returncode,
        "cli_wall_s": cli_wall_s,
        "official_records": records,
        "agent_ticks": len(ticks),
        "planning_ticks": len(planned),
        "aligned_camera_ticks": len(aligned),
        "unique_aligned_frames": len(unique),
        "camera_frames_matching_world": sum(
            row["frame"] == row["camera_frame_min"] for row in aligned
        ),
        "max_ego_speed_mps": max((row["speed_mps"] for row in planned), default=0),
        "moving_frames": sum(row["speed_mps"] > 1.0 for row in planned),
        "fresh_plan_wall_hz": (len(unique) - 1) / wall if wall and unique else None,
        "wall_tick_gap_ms": distribution(gaps),
        "timings_ms": performance,
        "torch_peak_allocated_mib": trace.get("peak_allocated_mib"),
        "torch_peak_reserved_mib": trace.get("peak_reserved_mib"),
        "active_process_gpu": process_gpu(
            path / "gpu-processes.log",
            {"server": server_pid, "evaluator": trace.get("evaluator_pid")},
            planned,
        ),
        "active_hardware": {
            key: distribution(
                sample[key] for sample in active if sample.get(key) is not None
            )
            for key in (
                "gpu_memory_mib",
                "gpu_pct",
                "gpu_memory_pct",
                "gpu_temp_c",
                "host_cpu_pct",
                "host_ram_used_mib",
                "server_cpu_pct",
                "server_rss_mib",
                "evaluator_cpu_pct",
                "evaluator_rss_mib",
            )
        },
    }
    if len(records) == 1:
        meta = records[0].get("meta", {})
        game, elapsed = meta.get("duration_game"), meta.get("duration_system")
        if game and elapsed:
            output["real_time_factor"] = game / elapsed
            output["route_tick_wall_hz"] = len(ticks) / elapsed
    (path / "summary.json").write_text(
        json.dumps(output, indent=2, allow_nan=False) + "\n"
    )
    return output


def sample_hardware(parent, server, gpu, output):
    evaluator = None
    psutil.cpu_percent()
    if server:
        server.cpu_percent()
    while parent.poll() is None:
        started = perf_counter()
        try:
            if evaluator is None:
                evaluator = next(
                    (
                        child
                        for child in psutil.Process(parent.pid).children(recursive=True)
                        if any(
                            arg.endswith("leaderboard_evaluator.py")
                            for arg in child.cmdline()
                        )
                    ),
                    None,
                )
            gpu_csv = subprocess.check_output(
                [
                    "nvidia-smi",
                    "-i",
                    str(gpu),
                    "--query-gpu=" + ",".join(GPU_FIELDS),
                    "--format=csv,noheader,nounits",
                ],
                text=True,
                timeout=2,
            )
            used, util, mem_util, temp = (
                float(value.strip()) for value in gpu_csv.split(",")
            )
            host = psutil.virtual_memory()
            row = {
                "monotonic_s": started,
                "gpu_memory_mib": used,
                "gpu_pct": util,
                "gpu_memory_pct": mem_util,
                "gpu_temp_c": temp,
                "host_cpu_pct": psutil.cpu_percent(),
                "host_ram_used_mib": (host.total - host.available) / 2**20,
            }
            for name, process in (("server", server), ("evaluator", evaluator)):
                if process and process.is_running():
                    row[f"{name}_cpu_pct"] = process.cpu_percent()
                    row[f"{name}_rss_mib"] = process.memory_info().rss / 2**20
            output.write(json.dumps(row) + "\n")
            output.flush()
        except (psutil.Error, subprocess.SubprocessError, ValueError) as exc:
            print(f"Hardware sample unavailable: {exc}", file=sys.stderr)
        try:
            parent.wait(timeout=max(0.05, 1 - (perf_counter() - started)))
        except subprocess.TimeoutExpired:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--route", type=int, default=25975, help="Official Bench2Drive XML route ID"
    )
    parser.add_argument("--port", type=int, default=2000)
    parser.add_argument("--traffic-manager-port", type=int, default=8000)
    parser.add_argument("--gpu", type=int, default=0)
    parser.add_argument(
        "--server-pid",
        type=int,
        help="Dedicated CarlaUE4 executable PID for per-process sampling",
    )
    parser.add_argument(
        "--video",
        action="store_true",
        help="Enable the official demo, input and debug videos",
    )
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS)
    parser.add_argument(
        "--checkpoint-dir",
        type=Path,
        default=CHECKPOINT,
        help="Directory containing config.yaml and one official model*.pth",
    )
    args = parser.parse_args()
    route = LEAD / f"src/lead/routes/benchmark_routes/bench2drive/{args.route}.xml"
    if not route.is_file():
        parser.error(f"Unknown official route {args.route}")
    if not (Path(read_dotenv("CARLA_ROOT", "")) / "CarlaUE4.sh").is_file():
        parser.error(
            "Set CARLA_ROOT in the local LEAD .env to the installed CARLA/sim directory"
        )
    checkpoint = args.checkpoint_dir.resolve()
    models = sorted(path.name for path in checkpoint.glob("model*.pth"))
    if not (checkpoint / "config.yaml").is_file() or len(models) != 1:
        parser.error("Checkpoint directory must contain config.yaml and one model*.pth")
    if checkpoint == CHECKPOINT and models != ["model_0030.pth"]:
        parser.error(
            "The default checkpoint must use the official seed 0 model_0030.pth"
        )
    server = psutil.Process(args.server_pid) if args.server_pid else None
    if server and not server.name().startswith("CarlaUE4"):
        parser.error("--server-pid must identify the CARLA binary")

    run = (
        args.runs_dir.resolve()
        / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{args.route}-{'video' if args.video else 'timed'}"
    )
    run.mkdir(parents=True)
    env = os.environ.copy()
    env.setdefault("PY123D_DATA_ROOT", str(ROOT / "CARLA/data"))
    env.setdefault("LEAD_OUTPUT_DIR_ROOT", str(args.runs_dir.resolve()))
    env["EVO_CARLA_PROBE_OUTPUT"] = str(run / "ticks.json")
    probe = str(Path(__file__).with_name("probe"))
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (probe, env.get("PYTHONPATH"))))
    env["LEAD_CONFIG"] = (
        "evaluation.produce_demo_video=true evaluation.produce_input_video=true "
        "evaluation.produce_debug_video=true evaluation.produce_debug_image=true "
        "evaluation.produce_frame_frequency=4"
        if args.video
        else ""
    )
    cmd = [
        sys.executable,
        "-Bu",
        "-m",
        "lead",
        "--checkpoint",
        str(checkpoint),
        "--routes",
        str(route),
        "--bench2drive",
        "--port",
        str(args.port),
        "--traffic-manager-port",
        str(args.traffic_manager_port),
        "--traffic-manager-seed",
        "0",
        "--gpu",
        str(args.gpu),
        "--output-dir",
        str(run / "evaluation"),
    ]
    print(f"Saving CARLA run to {run}", flush=True)
    print(f"Official launcher output: {run / 'launcher.log'}", flush=True)
    started = perf_counter()
    with (
        (run / "launcher.log").open("w") as log,
        (run / "hardware.jsonl").open("w") as hardware,
        (run / "gpu-processes.log").open("w") as gpu_log,
    ):
        monitor = subprocess.Popen(
            ["nvidia-smi", "pmon", "-s", "um", "-i", str(args.gpu), "-o", "DT"],
            stdout=gpu_log,
            stderr=subprocess.STDOUT,
        )
        try:
            launcher = subprocess.Popen(
                cmd,
                cwd=LEAD,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                sample_hardware(launcher, server, args.gpu, hardware)
            except KeyboardInterrupt:
                launcher.send_signal(signal.SIGINT)
            returncode = launcher.wait()
        finally:
            monitor.terminate()
            monitor.wait()
    summary = summarize(run, returncode, perf_counter() - started, args.server_pid)
    print(json.dumps(summary, indent=2, allow_nan=False), flush=True)
    if returncode or not summary["official_records"] or not summary["moving_frames"]:
        raise SystemExit(returncode or 1)


if __name__ == "__main__":
    main()
