"""Build a small synthetic evaluation fixture and optionally exercise Chrome."""

import argparse
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from threading import Thread

import av
from PIL import Image, ImageDraw
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

from dashboard import create_app
from phase6_evidence import FIXTURE_KIND, video_timing
from phase6_ingest import EvaluationStore, INCOMING, PROJECT_ROOT, SIM_FIXTURE_SHA, WAVE4_ROOT, load_bundle


RUN = "w4-synthetic-review"
ATTEMPT = "w4-fixture-attempt"
USERNAME, PASSWORD = "local-fixture-reviewer", "local-fixture-only"


def wire(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode()


def encode(path, observations):
    base = observations[0]["simulation_time_us"]
    time_base = Fraction(1, 20)
    with av.open(str(path), mode="w", options={"movflags": "faststart"}) as video:
        stream = video.add_stream("libx264", rate=20, options={"preset": "ultrafast", "tune": "zerolatency", "g": "1"})
        stream.width, stream.height, stream.pix_fmt = 640, 360, "yuv420p"
        stream.codec_context.thread_count = 1
        stream.codec_context.max_b_frames = 0
        for index, row in enumerate(observations):
            image = Image.new("RGB", (640, 360), (27 + index * 12, 49 + 9 * index, 67 + 12 * index))
            draw = ImageDraw.Draw(image)
            draw.rectangle((30, 26, 610, 334), outline=(190, 220, 230), width=3)
            draw.line((320, 155, 320, 275), fill=(214, 225, 227), width=3)
            draw.rectangle((293 + index * 9, 205, 347 + index * 9, 280), fill=(75, 198, 225))
            draw.text((54, 50), "SYNTHETIC TEST FIXTURE / NO CARLA VIDEO", fill="white")
            draw.text((54, 77), f'WORLD FRAME {row["world_frame"]}  /  SOURCE {row["simulation_time_us"]} us', fill="white")
            draw.text((54, 102), f'OBSERVATION {row["observation_id"] or "MISSING"}', fill="white")
            frame = av.VideoFrame.from_image(image)
            frame.pts = (row["simulation_time_us"] - base) // 50_000
            frame.time_base = time_base
            video.mux(stream.encode(frame))
        video.mux(stream.encode())


def build(root):
    root = Path(root).absolute()
    if not root.is_relative_to(WAVE4_ROOT) or root.resolve() != root:
        raise ValueError("Fixture output must be inside the canonical Wave 4 root")
    source = load_bundle(INCOMING / "sim-synthetic-v01", SIM_FIXTURE_SHA)
    root.mkdir(mode=0o700)
    fixture, evaluation, expert = (root / name for name in ("bundle", "evaluation", "empty-expert"))
    for folder in (fixture, evaluation, expert):
        folder.mkdir(mode=0o700)
    scope = {"evaluation_run_id": RUN, "attempt_id": ATTEMPT, "evaluation_batch_id": "w4-fixture-batch"}
    records = {name: [{**row, **scope} for row in rows] for name, rows in source.records.items()}
    original_event = records["official_events"][0]
    event_id = original_event["event_id"]
    records["official_events"].append({
        **original_event, "event_id": "off:fixture_missing_evidence",
        "original_event_key": "fixture:missing-evidence", "event_type": "TEST_MISSING_EVIDENCE",
        "occurred_world_frame": None, "occurred_simulation_time_us": None, "occurred_route_time_us": None,
        "occurred_time_missing_reason": "fixture intentionally omits original occurrence",
    })
    for name, rows in records.items():
        (fixture / f"{name}.jsonl").write_bytes(b"".join(map(wire, rows)))
    video = fixture / "fixture.mp4"
    encode(video, records["observations"])
    time_base, pts = video_timing(video.read_bytes())
    if len(pts) != len(records["observations"]):
        raise ValueError("Unexpected fixture encoded frame count")
    timeline = {**scope, "video_sha256": sha256(video.read_bytes()).hexdigest(), "time_base": time_base,
                "frames": [{"world_frame": row["world_frame"], "observation_id": row["observation_id"],
                            "simulation_time_us": row["simulation_time_us"], "pts": timestamp,
                            "pts_us": round(timestamp * Fraction(*time_base) * 1_000_000)}
                           for row, timestamp in zip(records["observations"], pts)]}
    (fixture / "video_timeline.json").write_bytes(wire(timeline))
    diagnosis = {**scope, "events": [{"event_id": event_id, "event_revision": original_event["revision"],
                  "rule_id": "SYNTHETIC_REUSED_PLAN", "rule_version": "fixture-rule/v1",
                  "evidence_state": "partial", "evidence_world_frames": [10, 11, 12, 13],
                  "automatic_diagnosis": {"explanation": "프레임 11에서 이전 예측이 재사용된 합성 사례입니다.",
                                          "candidate_causes": ["CONTROL_SUSPECTED"],
                                          "observed_metrics": {"prediction_age_us": 50_000},
                                          "contradictory_evidence": "재사용 자체로 인과관계를 확정할 수 없음"}}]}
    (fixture / "automatic_diagnosis.json").write_bytes(wire(diagnosis))
    sources = {file.name: {"bytes": file.stat().st_size, "sha256": sha256(file.read_bytes()).hexdigest()}
               for file in sorted(fixture.iterdir())}
    manifest = {**source.manifest, **scope, "files": sources, "evidence_kind": FIXTURE_KIND,
                "evaluation_set_id": "synthetic-technical-verification", "model_id": "synthetic-fixture-model",
                "template_manifest_sha256": SIM_FIXTURE_SHA}
    raw = wire(manifest)
    (fixture / "manifest.json").write_bytes(raw)
    digest = sha256(raw).hexdigest()
    bundle, created = EvaluationStore(evaluation).ingest(fixture, digest)
    if not created:
        raise ValueError("Fixture is already present")
    return bundle, evaluation, expert, event_id


def fixture_app(expert, evaluation, *, enabled=True):
    return create_app(expert, USERNAME, {"username": USERNAME, "password_hash": generate_password_hash(PASSWORD),
                                       "secret_key": os.urandom(32)}, "verification",
                      evaluation_root=evaluation, evaluation_test_reviews=enabled)


def browser_main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output = args.output.absolute()
    if WAVE4_ROOT.resolve() != WAVE4_ROOT:
        raise ValueError("Expected a direct Wave 4 directory")
    WAVE4_ROOT.mkdir(mode=0o700, exist_ok=True)
    bundle, evaluation, expert, event = build(args.output)
    server = make_server("127.0.0.1", 0, fixture_app(expert, evaluation), ssl_context="adhoc", threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        browser_script = Path(__file__).with_name("phase6_review_browser.cjs")
        playwright = (PROJECT_ROOT / ".phase511-dashboard/.validation/node_modules/playwright-core").resolve(strict=True)
        if not playwright.is_relative_to(PROJECT_ROOT):
            raise ValueError("Browser driver is outside the project")
        # Chrome's Unix socket names need a short temporary path, including its generated suffix.
        browser_tmp = PROJECT_ROOT / ".phase6-browser-tmp"
        if browser_tmp.resolve() != browser_tmp:
            raise ValueError("Browser temporary directory is not canonical")
        browser_tmp.mkdir(mode=0o700, exist_ok=True)
        subprocess.run(["node", str(browser_script), str(playwright), str(args.output),
                        f"https://127.0.0.1:{server.server_port}", RUN, ATTEMPT, bundle.digest, event], check=True,
                       env={**os.environ, "FIXTURE_TEST_USERNAME": USERNAME, "FIXTURE_TEST_PASSWORD": PASSWORD,
                            "TMPDIR": str(browser_tmp), "TMP": str(browser_tmp), "TEMP": str(browser_tmp),
                            "LD_LIBRARY_PATH": ""})
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    browser_main()
