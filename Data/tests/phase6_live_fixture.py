"""Produce explicitly CPU-only fixtures for the CARLA intake structure."""

import argparse
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path

from phase6_ingest import INCOMING, SIM_FIXTURE_SHA, load_bundle, require
from phase6_live import CARLA, FILES, FIXTURE_ROOT, INTAKE, SCHEMA, STREAMS, TEST, role_for


def wire(row):
    return (json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def write(root, rel, data):
    path = root / rel
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    path.write_bytes(data)


def write_stream(root, path, sequence):
    write(root, path, b"".join(map(wire, sequence)))


def seal_fixture(root, meta, *, recapture=True):
    if recapture and (root / FILES["capture_manifest"]).is_file():
        path = root / FILES["capture_manifest"]
        producer = json.loads(path.read_bytes())
        producer["files"] = {Path(FILES[key]).name: {
            "bytes": (root / FILES[key]).stat().st_size, "sha256": sha256((root / FILES[key]).read_bytes()).hexdigest(),
        } for key in STREAMS if (root / FILES[key]).is_file()}
        path.write_bytes(wire(producer))
    files = {}
    for path in sorted(root.rglob("*")):
        if path.name == INTAKE or not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        role, media = role_for(relative)
        files[relative] = {"role": role, "media_id": media, "bytes": path.stat().st_size, "sha256": sha256(path.read_bytes()).hexdigest()}
    raw = wire({**meta, "files": files})
    write(root, INTAKE, raw)
    return sha256(raw).hexdigest()


def encode_clip(path, observations, large):
    import av
    import numpy as np
    from PIL import Image, ImageDraw

    width, height = (1280, 720) if large else (320, 180)
    rng = np.random.default_rng(14)
    with av.open(str(path), "w", options={"movflags": "faststart"}) as out:
        stream = out.add_stream("libx264", rate=20, options={"crf": "0", "g": "1", "preset": "ultrafast", "tune": "zerolatency"})
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.codec_context.thread_count = 1
        stream.codec_context.max_b_frames = 0
        for index, observation in enumerate(observations):
            image = (Image.fromarray(rng.integers(0, 256, (height, width, 3), dtype=np.uint8)) if large
                     else Image.new("RGB", (width, height), (36 + index * 18, 84, 110)))
            draw = ImageDraw.Draw(image)
            draw.rectangle((5, 5, 305, 54), fill="black")
            draw.text((13, 15), f'CPU CONTRACT FIXTURE · FRAME {observation["world_frame"]}', fill="white")
            frame = av.VideoFrame.from_image(image)
            frame.pts, frame.time_base = index, Fraction(1, 20)
            out.mux(stream.encode(frame))
        out.mux(stream.encode())
    with av.open(str(path)) as media:
        return [(frame.pts, str(frame.time_base)) for frame in media.decode(video=0)]


def set_up(source, *, mode="lightweight", large=False, run="fixture-live-run", attempt="attempt-1"):
    root = Path(source).absolute()
    require(root.is_relative_to(FIXTURE_ROOT) and root.resolve() == root, "fixture must stay inside the CPU fixture area")
    root.mkdir(mode=0o700)
    inherited = load_bundle(INCOMING / "sim-synthetic-v01", SIM_FIXTURE_SHA)
    identity = {"evaluation_batch_id": "fixture-live-batch", "evaluation_run_id": run, "attempt_id": attempt, "route_id": 17569}
    rows = {name: [{**row, **identity} for row in data] for name, data in inherited.records.items()}
    execution = "error" if mode == "absent" else "interrupted" if mode == "partial" else "completed"
    capture = "absent" if mode == "absent" else "partial" if mode == "partial" else "complete"
    write(root, FILES["run_manifest"], wire({"source_kind": TEST, "run_id": identity["evaluation_batch_id"], "set": "synthetic-only"}))
    write(root, FILES["attempt_manifest"], wire({**identity, "source_kind": TEST, "execution_state": execution,
                                                "official_record_route_id": "RouteScenario_17569"}))
    if execution == "completed":
        write(root, FILES["official_evaluation"], wire({"_checkpoint": {"records": [
            {"route_id": "RouteScenario_17569", "status": "Failed - Agent blocked", "scores": {"score_route": 12.0}},
        ]}}))
    if capture != "absent":
        producer = {**inherited.manifest, **identity, "source_kind": TEST, "capture_state": capture}
        write(root, FILES["capture_manifest"], wire(producer))
        write(root, FILES["capture_status"], wire({"state": capture, "reason": "fixture interruption" if capture == "partial" else None}))
        if large:
            for row in rows["observations"]:
                row["cpu_contract_padding"] = "x" * 900_000
        for key in STREAMS:
            if mode != "partial" or key != "controls":
                write_stream(root, FILES[key], rows[key])
    if mode == "triggered":
        observations = rows["observations"]
        first, last = observations[0], observations[-1]
        typed = {"schema": "phase6/v0.1", **identity}

        def context(index):
            return {**typed, **{key: observations[index][key] for key in (
                "world_frame", "simulation_time_us", "route_time_us", "monotonic_time_ns",
            )}}

        write_stream(root, FILES["candidates"], [{**context(1), "candidate_id": "candidate-1", "prediction_id": "pred:1"}])
        write_stream(root, FILES["failures"], [{**context(2), "failure_event_id": "failure-1", "candidate_id": "candidate-1",
                                                "official_event_id": rows["official_events"][0]["event_id"]}])
        write_stream(root, FILES["evidence"], [{**typed, "evidence_id": "evidence-1", "failure_event_id": "failure-1", "state": "complete",
                                                "start_world_frame": first["world_frame"], "end_world_frame": last["world_frame"],
                                                "start_simulation_time_us": first["simulation_time_us"],
                                                "end_simulation_time_us": last["simulation_time_us"], "media_id": "clip-1"}])
        video = root / "capture/media/clip-1/video.mp4"
        video.parent.mkdir(mode=0o700, parents=True)
        pts = encode_clip(video, observations, large)
        write_stream(root, "capture/media/clip-1/pts.jsonl", [
            {**identity, "pts": stamp, "pts_time_base": time_base, **{k: row[k] for k in (
                "world_frame", "simulation_time_us", "route_time_us", "observation_id",
            )}} for row, (stamp, time_base) in zip(observations, pts, strict=True)
        ])
    missing_state = "execution_error" if mode == "absent" else "interrupted" if mode == "partial" else "not_enabled_lightweight"
    absent = {role for role, path in FILES.items() if not (root / path).is_file()} | (set() if mode == "triggered" else {"media"})
    meta = {"schema": SCHEMA, "source_kind": TEST, "contract_under_test": CARLA, "producer_commit": None, "data_role": "evaluation_only",
            "pilot_id": "contract-fixture-pilot", **identity, "execution_state": execution, "capture_state": capture,
            "capture_mode": "lightweight" if mode == "lightweight" else "triggered",
            "missing_roles": {role: {"state": missing_state, "reason": f"CPU fixture intentionally omits {role}"} for role in absent}}
    return seal_fixture(root, meta)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging", type=Path)
    parser.add_argument("--mode", choices=("triggered", "lightweight", "partial", "absent"), default="triggered")
    parser.add_argument("--large", action="store_true")
    args = parser.parse_args()
    print(set_up(args.staging, mode=args.mode, large=args.large))
