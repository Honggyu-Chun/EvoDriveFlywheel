"""Build a labeled CPU-only reference from the verified a669 and legacy Full inputs."""

from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from uuid import UUID, uuid5

from PIL import Image, ImageDraw

from phase6_frozen_sim import STOP_COMMIT, verifier_tools
from phase6_replay_comparison import SYNTHETIC_REFERENCE
from phase6_sim_export_check import native_role


BATCH = "eabde0a9fe374a89b7efce580e0500a6"
ATTEMPT = "000001-fa592c4ce070bf45d78e428ef006b0cc"
SCOPE = {"evaluation_batch_id": BATCH, "evaluation_run_id": uuid5(UUID(BATCH), "route/27529").hex,
         "attempt_id": ATTEMPT, "route_id": 27529}
EVIDENCE = "phase6-evidence"


def shifted(value, key=""):
    if isinstance(value, dict):
        return {name: shifted(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [shifted(item) for item in value]
    if key in SCOPE:
        return SCOPE[key]
    if type(value) is int and (key.endswith("world_frame") or key == "sensor_frame"):
        return value + 1000
    if type(value) is int and (key.endswith("simulation_time_us") or key == "sensor_time_us"):
        return value + 20_000_000
    if type(value) is int and key.endswith("route_time_us"):
        return value + 1_000_000
    if key in ("observation_id", "source_observation_id") and isinstance(value, str) and value.startswith("obs:"):
        return f"obs:{int(value[4:]) + 1000}"
    return value


def read(path):
    return json.loads(path.read_bytes())


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def write(path, obj, *, journal=False):
    values = obj if journal else [obj]
    path.write_bytes(b"".join(json.dumps(value, sort_keys=True).encode() + b"\n" for value in values))


def spec(path):
    raw = path.read_bytes()
    return {"bytes": len(raw), "sha256": sha256(raw).hexdigest()}


def build_cpu_reference(donor, primary, target, scratch):
    target.mkdir(parents=True)
    for dirname in ("phase6", "official", f"{EVIDENCE}/reference-jpeg"):
        (target / dirname).mkdir(parents=True, exist_ok=True)
    run = read(donor / "run.json")
    run.update(run_id=BATCH, fixture_provenance=SYNTHETIC_REFERENCE,
               fixture_donor_manifest_sha256=spec(donor / "manifest.json")["sha256"],
               fixture_status_donor_manifest_sha256=spec(primary / "manifest.json")["sha256"])
    run["phase6_evidence"]["mode"] = "light"
    write(target / "run.json", run)
    write(target / "attempt.json", dict(read(donor / "attempt.json"), run_id=BATCH, **SCOPE))
    for path in ("outcome.json", "official/checkpoint_endpoint.json"):
        (target / path).write_bytes((primary / path).read_bytes())
    telemetry = shifted(read(donor / "phase6/manifest.json"))
    journals = ("observations.jsonl", "predictions.jsonl", "controls.jsonl")
    for name in journals:
        rel = Path("phase6") / name
        write(target / rel, [shifted(row) for row in rows(donor / rel)], journal=True)
    telemetry["files"] = {name: spec(target / "phase6" / name) for name in journals}
    write(target / "phase6/manifest.json", telemetry)
    (target / "phase6/status.json").write_bytes((donor / "phase6/status.json").read_bytes())

    frames = [shifted(row) for row in rows(donor / EVIDENCE / "reference-jpeg.jsonl")]
    for row in frames:
        world = row["world_frame"]
        image = Image.new("RGB", (384, 384), (31, 61, 80))
        draw = ImageDraw.Draw(image)
        draw.text((22, 120), "SYNTHETIC REFERENCE", fill="white", font_size=26)
        draw.text((22, 175), f"CPU fixture - frame {world}", fill="white", font_size=20)
        row["path"] = f"{world}.jpg"
        packet = target / EVIDENCE / "reference-jpeg" / row["path"]
        image.save(packet, "JPEG", quality=80)
        row.update(spec(packet))
    with verifier_tools(scratch, STOP_COMMIT) as tools:
        module_spec = spec_from_file_location("fixture_phase6_video", tools / "CARLA/tools/probe/phase6_video.py")
        video = module_from_spec(module_spec)
        module_spec.loader.exec_module(video)
        media, mapping = video.mux_frames(target / EVIDENCE / "reference.mkv", target / EVIDENCE / "reference-jpeg",
                                          frames, nominal_hz=20, byte_limit=2 * 1024 * 1024)
    write(target / EVIDENCE / "reference-jpeg.jsonl", frames, journal=True)
    write(target / EVIDENCE / "reference-pts.jsonl", mapping, journal=True)
    reference = read(donor / EVIDENCE / "reference.json")
    reference.update(actual_first=frames[0], actual_last=frames[-1], video=media, jpeg_bytes=sum(row["bytes"] for row in frames))
    write(target / EVIDENCE / "reference.json", reference)
    status = shifted(read(donor / EVIDENCE / "status.json"))
    status.update(state="complete", details=False, counts={"world_ticks": len(frames), "reference_frames": len(frames)},
                  clip_jpeg_bytes=0, clip_video_bytes=0, journal_bytes=0, peaks={})
    write(target / EVIDENCE / "status.json", status)

    manifest = dict(read(donor / "manifest.json"), **SCOPE)
    manifest["profile"]["mode"] = "light"
    for field in ("exposures", "official_events"):
        manifest["telemetry"]["records"][field] = 0
        manifest["telemetry"]["streams"][field] = "no_records"
    manifest["telemetry"]["official_event_audit"]["counts"]["vehicle_blocked"].update(official=0, observed=0)
    manifest["evidence"].update(state="complete", reason=None, clip_media="not_requested", detections=0,
                                source_clips=0, published_clip_rows=0)
    manifest["files"] = {
        path.relative_to(target).as_posix(): {**spec(path), "role": native_role(path.relative_to(target).as_posix())}
        for path in target.rglob("*") if path.is_file()
    }
    manifest["payload_bytes"] = sum(file["bytes"] for file in manifest["files"].values())
    write(target / "manifest.json", manifest)
    return spec(target / "manifest.json")["sha256"]
