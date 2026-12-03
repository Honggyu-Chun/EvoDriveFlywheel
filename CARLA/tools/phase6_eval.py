"""Validate and run the pinned Phase 6 Wave 1 evaluation plans."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
from importlib import metadata
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4
from xml.etree import ElementTree

import phase6_frozen_inputs
from phase6_frozen_inputs import (
    CHECKPOINT,
    CONFIG,
    ROUTE_XMLS,
    WEIGHT,
    FrozenInputs,
    InputDrift,
)
from probe import phase6_exposure_contract as exposure
from probe.phase6_records import Identity


CARLA = Path(__file__).resolve().parents[1]
RUNNER_REPO = CARLA.parent
RUNNER_SCHEMA = "phase6-evaluation-runner/v1"
RUNNER_LOCK = ".phase6-runner.json"
RUNNER_SOURCES = (
    "CARLA/tools/phase6_eval.py",
    "CARLA/tools/phase6_frozen_inputs.py",
)
MANIFEST = CARLA / "phase6_routes.json"
BASELINE = CARLA / "tools/run_carla_baseline.py"
PROBE = CARLA / "tools/probe/sitecustomize.py"
ROUTES = Path("src/lead/routes/benchmark_routes/bench2drive")
BUNDLE = Path(
    "3rd_party/leaderboard/bench2drive/leaderboard/data/drivetransformer_bench2drive_dev10.xml"
)
MODEL = Path("TFv6/checkpoints/visiononly_resnet34_v1.5.1/seed0")
RUN_ID = re.compile(r"[0-9a-f]{32}")
ATTEMPT_ID = re.compile(r"[0-9]{6}-[0-9a-f]{32}")
TIER_SOURCES = ("phase6_tiers.py", "phase6_tier_context.py", "phase6_video.py")
LEVEL_C_ROUTES = (3255, 26405)
LEVEL_C_SCHEMA = "phase6-level-c-observation/candidate-v1"
LEVEL_C_SOURCES = ("phase6_level_c_observer.py", "phase6_level_c_runtime.py")
LEVEL_C_TECHNICAL = "technical_validation_only"
LEVEL_C_DEV10 = "dev10_first_capture"
COMPLETED = {"Completed", "Perfect"}
DRIVING_FAILURES = {
    "Failed",
    "Failed - Agent timed out",
    "Failed - Agent got blocked",
    "Failed - Agent deviated from the route",
}
TERMINAL = {"completed", "driving_failed"}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def runner_git(root, *argv):
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    env["GIT_NO_LAZY_FETCH"] = "1"
    try:
        return subprocess.check_output(
            [
                "git",
                "--no-replace-objects",
                "-c",
                "protocol.allow=never",
                "-C",
                str(root),
                *argv,
            ],
            env=env,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(
            f"Phase 6 Runner Git source is unavailable ({argv[0]})"
        ) from error


def committed_runner_sources(root, commit):
    top = Path(
        os.fsdecode(runner_git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))
    )
    if top.resolve() != root:
        raise ValueError(
            "Phase 6 Runner requires its own Git checkout or an external commit pin"
        )
    if (
        not isinstance(commit, str)
        or not re.fullmatch(r"[0-9a-f]{40}", commit)
        or runner_git(root, "cat-file", "-t", commit).strip() != b"commit"
    ):
        raise ValueError("Invalid Phase 6 Runner commit")
    tree = runner_git(root, "ls-tree", "-z", commit, "--", *RUNNER_SOURCES)
    blobs = {}
    for entry in tree.split(b"\0")[:-1]:
        descriptor, name = entry.split(b"\t", 1)
        mode, kind, object_id = descriptor.decode("ascii").split()
        if kind == "blob" and mode in ("100644", "100755"):
            blobs[name.decode("ascii")] = object_id
    if blobs.keys() != set(RUNNER_SOURCES):
        raise ValueError("Phase 6 Runner commit must contain both regular source blobs")
    return {
        name: hashlib.sha256(
            runner_git(root, "cat-file", "blob", blobs[name])
        ).hexdigest()
        for name in RUNNER_SOURCES
    }


def verify_runner_provenance(value, *, expected_commit=None, source_root=None):
    """Verify a Run claim using Git objects or an independently pinned archive."""
    if (
        not isinstance(value, dict)
        or value.keys() != {"schema", "commit", "sources"}
        or value["schema"] != RUNNER_SCHEMA
        or not isinstance(value["commit"], str)
        or not re.fullmatch(r"[0-9a-f]{40}", value["commit"])
        or not isinstance(value["sources"], dict)
        or value["sources"].keys() != set(RUNNER_SOURCES)
        or not all(
            isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)
            for sha in value["sources"].values()
        )
    ):
        raise ValueError("Invalid Phase 6 Runner provenance")
    if expected_commit is not None:
        if expected_commit != value["commit"]:
            raise ValueError("Phase 6 Runner commit differs from the external pin")
        for name in RUNNER_SOURCES:
            path = source_root / name
            if (
                path.resolve() != path
                or not path.is_file()
                or sha256(path) != value["sources"][name]
            ):
                raise ValueError(
                    f"Phase 6 Runner archive source differs from the declared SHA-256: {name}"
                )
    elif value["sources"] != committed_runner_sources(RUNNER_REPO, value["commit"]):
        raise ValueError(
            "Phase 6 Runner provenance differs from the committed source blobs"
        )


def verified_runner_checkout(root, source_files):
    """Bind the source paths used for execution to this checkout's HEAD."""
    commit = runner_git(root, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
    sources = committed_runner_sources(root, commit)
    for name, path in zip(RUNNER_SOURCES, source_files, strict=True):
        if (
            path.resolve() != root / name
            or not path.is_file()
            or sha256(path) != sources[name]
        ):
            raise ValueError(f"Phase 6 Runner source differs from HEAD: {name}")
    if (
        runner_git(root, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
        != commit
    ):
        raise ValueError("Phase 6 Runner HEAD changed during verification")
    return {"schema": RUNNER_SCHEMA, "commit": commit, "sources": sources}


def current_runner_provenance():
    return verified_runner_checkout(
        RUNNER_REPO, (Path(__file__), Path(phase6_frozen_inputs.__file__))
    )


def require_current_runner(expected):
    if current_runner_provenance() != expected:
        raise ValueError("Phase 6 Runner commit changed before launch")


def project_path(root, path):
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes project root: {path} -> {resolved}")
    return resolved


def verify_file(path, expected, label):
    if not path.is_file() or sha256(path) != expected:
        raise ValueError(f"{label} missing or SHA-256 mismatch: {path}")
    return path


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    draft = path.with_suffix(".json.partial")
    draft.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    draft.replace(path)


def xml_routes(path):
    root = ElementTree.parse(path).getroot()
    if root.tag != "routes":
        raise ValueError(f"Invalid routes XML root in {path}")
    return root.findall("route")


def route_content(node):
    return (
        node.tag,
        tuple(sorted(node.attrib.items())),
        (node.text or "").strip(),
        tuple(route_content(child) for child in node),
    )


def checked_routes(manifest, lead, official):
    benchmark = manifest["benchmark_source"]
    public = xml_routes(
        verify_file(official, benchmark["sha256"], "Official Dev10 XML")
    )
    bundled = xml_routes(
        verify_file(
            project_path(lead, lead / BUNDLE),
            benchmark["lead_bundle_sha256"],
            "LEAD Dev10 bundle",
        )
    )
    sets = manifest["sets"]
    order = [str(row["route"]) for row in sets["dev10"]]
    if len(order) != 10 or [node.get("id") for node in public] != order:
        raise ValueError("Official Dev10 order does not match the manifest")
    if [route_content(node) for node in public] != [
        route_content(node) for node in bundled
    ]:
        raise ValueError(
            "LEAD Dev10 bundle differs from the official route definitions"
        )
    if [row["route"] for row in sets["set_a"]] != [27529, 25975]:
        raise ValueError("Set A differs from the pinned regression pair")
    checked = {}
    for row in sets["dev10"] + sets["set_a"]:
        route = row["route"]
        if route in checked:
            raise ValueError(f"Duplicate route ID {route}")
        split = xml_routes(
            verify_file(
                project_path(lead, lead / ROUTES / f"{route}.xml"),
                row["xml_sha256"],
                f"Route {route} XML",
            )
        )
        scenario = split[0].find("./scenarios/scenario") if len(split) == 1 else None
        if (
            scenario is None
            or split[0].get("id") != str(route)
            or split[0].get("town") != row["town"]
            or scenario.get("type") != row["scenario"]
        ):
            raise ValueError(f"Unexpected ID, map or scenario for route {route}")
        if str(route) in order and route_content(split[0]) != route_content(
            public[order.index(str(route))]
        ):
            raise ValueError(
                f"Route {route} differs from the official Dev10 definition"
            )
        checked[route] = row
    return checked


def validate(manifest, runtime, official, *, resume=False):
    official = project_path(runtime, official)
    lead = project_path(runtime, runtime / "TFv6/lead")
    if (
        subprocess.check_output(
            ["git", "-C", str(lead), "rev-parse", "HEAD"], text=True
        ).strip()
        != manifest["protocol"]["lead_revision"]
    ):
        raise ValueError("Unexpected LEAD revision")
    if subprocess.check_output(
        ["git", "-C", str(lead), "status", "--porcelain", "--untracked-files=no"]
    ).strip():
        raise ValueError("LEAD checkout has tracked worktree changes")
    direct = metadata.distribution("py123d").read_text("direct_url.json")
    if (
        direct is None
        or json.loads(direct).get("vcs_info", {}).get("commit_id")
        != manifest["protocol"]["py123d_revision"]
    ):
        raise ValueError("Unexpected py123d revision. Use the pinned project Python.")
    version_file = project_path(runtime, runtime / "CARLA/sim/VERSION")
    if version_file.read_text().strip() != manifest["protocol"]["carla_version"]:
        raise ValueError("Unexpected CARLA version")
    if resume:
        benchmark = manifest["benchmark_source"]
        verify_file(official, benchmark["sha256"], "Official Dev10 XML")
        verify_file(
            project_path(lead, lead / BUNDLE),
            benchmark["lead_bundle_sha256"],
            "LEAD Dev10 bundle",
        )
        return {row["route"]: row for rows in manifest["sets"].values() for row in rows}
    model = project_path(runtime, runtime / MODEL)
    if {p.name for p in model.glob("model*.pth")} != {"model_0030.pth"}:
        raise ValueError("Expected exactly the official model_0030.pth")
    verify_file(
        project_path(runtime, model / "model_0030.pth"),
        manifest["model"]["checkpoint_sha256"],
        "Checkpoint",
    )
    verify_file(
        project_path(runtime, model / "config.yaml"),
        manifest["model"]["config_sha256"],
        "Model config",
    )
    return checked_routes(manifest, lead, official)


def select_routes(manifest, route_set, requested):
    ordered = [row["route"] for row in manifest["sets"][route_set]]
    if requested is None:
        return ordered
    if (
        not requested
        or len(requested) != len(set(requested))
        or not set(requested) <= set(ordered)
    ):
        raise ValueError(f"Unknown, empty or duplicate route selection for {route_set}")
    wanted = set(requested)
    return [route for route in ordered if route in wanted]


@contextmanager
def lock(path):
    with path.open("a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(f"Evaluation lock is held: {path}") from error
        yield


def process_args():
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            yield path.read_bytes().split(b"\0")
        except OSError:
            continue


def attempt_active(attempt):
    prefix = os.fsencode(attempt.resolve())
    return any(
        arg == prefix or arg.startswith(prefix + b"/")
        for args in process_args()
        for arg in args
    )


def outcome(attempt, route, returncode, recovered=False):
    item = {
        "state": "interrupted" if recovered else "infrastructure_error",
        "launcher_exit_code": returncode,
        "recorded_at": utc_now(),
        "official_artifact": None,
        "official_record": None,
    }
    candidates = list(attempt.glob("*/evaluation/checkpoint_endpoint.json"))
    if len(candidates) != 1:
        return item | {"reason": "missing_or_ambiguous_official_checkpoint"}
    file = candidates[0]
    file.resolve().relative_to(attempt.resolve())
    raw = file.read_bytes()
    item["official_artifact"] = {
        "path": str(file.relative_to(attempt)),
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    try:
        report = json.loads(raw)
        records = report["_checkpoint"]["records"]
        progress = report["_checkpoint"]["progress"]
        if len(records) != 1 or records[0]["route_id"] != f"RouteScenario_{route}_rep0":
            raise ValueError("unexpected_official_route")
        record = records[0]
        status = record["status"]
        if (
            progress != [1, 1]
            or report.get("entry_status") != "Finished"
            or report.get("eligible") is not True
        ):
            raise ValueError("official_checkpoint_incomplete_or_ineligible")
        if status not in COMPLETED | DRIVING_FAILURES:
            raise ValueError(f"official_non_driving_status: {status}")
        if any(
            type(record["scores"][name]) not in (int, float)
            or not math.isfinite(record["scores"][name])
            for name in ("score_route", "score_penalty", "score_composed")
        ):
            raise ValueError("invalid_official_scores")
    except (ValueError, KeyError, IndexError, TypeError) as error:
        return item | {"reason": str(error)}
    return item | {
        "state": "completed" if status in COMPLETED else "driving_failed",
        "official_record": record,
        "recovered": recovered,
    }


def reject_input_outcome(item, reason):
    return {
        **item,
        "state": "infrastructure_error",
        "reason": reason,
        "official_record": None,
    }


def previous_attempts(route_dir, route, inputs):
    prior = []
    for attempt in sorted(route_dir.iterdir()):
        if not attempt.is_dir() or not ATTEMPT_ID.fullmatch(attempt.name):
            continue
        attempt = project_path(route_dir, attempt)
        result = project_path(attempt, attempt / "outcome.json")
        if not result.exists():
            if attempt_active(attempt):
                raise ValueError(
                    f"A prior launcher or evaluator still references {attempt}"
                )
            recovered = outcome(attempt, route, None, recovered=True)
            metadata = read_json(project_path(attempt, attempt / "attempt.json"))
            if "input_snapshot" in metadata and (
                inputs.anchor is None or metadata["input_snapshot"] != inputs.check()
            ):
                recovered = reject_input_outcome(
                    recovered, "frozen_input_continuity_unverified_after_interruption"
                )
            write_json(result, recovered)
        saved = read_json(result)
        artifact = saved["official_artifact"]
        if artifact is not None:
            file = (attempt / artifact["path"]).resolve()
            file.relative_to(attempt.resolve())
            if (
                not file.is_file()
                or file.stat().st_size != artifact["bytes"]
                or sha256(file) != artifact["sha256"]
            ):
                raise ValueError(f"Stored official artifact changed: {file}")
        prior.append(saved)
    return prior


def attempt_plan(run, routes, inputs, reevaluate=None):
    available = {}
    for route in routes:
        folder = project_path(run, run / "attempts" / str(route))
        folder.mkdir(parents=True, exist_ok=True)
        available[route] = (folder, previous_attempts(folder, route, inputs))
    if reevaluate is not None:
        if (
            reevaluate not in available
            or not available[reevaluate][1]
            or available[reevaluate][1][-1]["state"] not in TERMINAL
        ):
            raise ValueError(
                "Explicit reevaluation requires a terminal result in this run"
            )
        return [(reevaluate, *available[reevaluate])]
    return [
        (route, folder, prior)
        for route, (folder, prior) in available.items()
        if not prior or prior[-1]["state"] not in TERMINAL
    ]


def run_attempt(run_id, route, folder, prior, inputs, launcher):
    snapshot = inputs.check()
    attempt = folder / f"{len(prior) + 1:06d}-{uuid4().hex}"
    attempt.mkdir()
    identity = Identity.for_attempt(run_id, route, attempt.name)
    write_json(
        attempt / "attempt.json",
        {
            "run_id": run_id,
            "evaluation_batch_id": identity.evaluation_batch_id,
            "evaluation_run_id": identity.evaluation_run_id,
            "attempt_id": attempt.name,
            "route": route,
            "started_at": utc_now(),
            "input_snapshot": snapshot,
        },
    )
    try:
        returncode = launcher(route, attempt)
        result = outcome(attempt, route, returncode)
    except OSError as error:
        result = {
            "state": "infrastructure_error",
            "recorded_at": utc_now(),
            "reason": str(error),
            "launcher_exit_code": None,
            "official_artifact": None,
            "official_record": None,
        }
    drift = None
    try:
        inputs.check()
    except InputDrift as error:
        drift = str(error)
        result = reject_input_outcome(result, drift)
    write_json(attempt / "outcome.json", result)
    return {
        "route": route,
        "attempt_id": attempt.name,
        "evaluation_run_id": identity.evaluation_run_id,
        "state": result["state"],
        **({"input_error": drift} if drift is not None else {}),
    }


def launch_baseline(runtime, route, attempt, args, *, inputs=None, provenance=None):
    data = project_path(runtime, attempt / "evaluation-data")
    tmp = project_path(runtime, attempt / "tmp")
    cache = project_path(
        runtime, args.runs_dir.resolve().parent / ".phase6-runtime-cache"
    )
    cache_paths = {
        key: project_path(runtime, cache / folder)
        for key, folder in {
            "XDG_CACHE_HOME": ".",
            "NUMBA_CACHE_DIR": "numba",
            "CUDA_CACHE_PATH": "cuda",
            "TORCH_HOME": "torch",
            "TORCH_EXTENSIONS_DIR": "torch-extensions",
            "TORCHINDUCTOR_CACHE_DIR": "torchinductor",
            "TRITON_CACHE_DIR": "triton",
            "HF_HOME": "huggingface",
            "HF_HUB_CACHE": "huggingface/hub",
            "HUGGINGFACE_HUB_CACHE": "huggingface/hub",
            "HF_DATASETS_CACHE": "huggingface/datasets",
            "MPLCONFIGDIR": "matplotlib",
        }.items()
    }
    for directory in cache_paths.values():
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp.mkdir(mode=0o700)
    data.mkdir(mode=0o700)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("EVO_CARLA_", "EVO_PHASE6_"))
        and key not in ("PYTHONPATH", "LEAD_RUNTIME_TYPE_CHECKING")
    }
    env.update(
        {key: str(path) for key, path in cache_paths.items()},
        TMPDIR=str(tmp),
        TMP=str(tmp),
        TEMP=str(tmp),
        PYTHONDONTWRITEBYTECODE="1",
        CARLA_ROOT=str(runtime / "CARLA/sim"),
        CARLA_QUALITY_LEVEL="Epic",
        LEAD_OUTPUT_DIR_ROOT=str(attempt),
        PY123D_DATA_ROOT=str(data),
        NUMBA_NUM_THREADS="2",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    lead = runtime / "TFv6/lead"
    checkpoint = inputs.checkpoint if inputs is not None else runtime / MODEL
    route_xml = (
        inputs.route_xml(route)
        if inputs is not None
        else lead / ROUTES / f"{route}.xml"
    )
    mode, reference = capture_options(args)
    overview, cameras = tier_options(args)
    if mode != "baseline" or reference or overview or cameras:
        env.update(
            EVO_PHASE6_CONTEXT=str(attempt / "attempt.json"),
            EVO_PHASE6_ROUTE_XML=str(route_xml),
        )
    if mode == "full":
        env["EVO_PHASE6_DETAILS"] = "1"
    if reference:
        env["EVO_PHASE6_FULL_REFERENCE"] = "1"
    if overview:
        env["EVO_PHASE6_ROUTE_VIDEO"] = "1"
    if cameras:
        env["EVO_PHASE6_SIX_CAMERAS"] = "1"
    if getattr(args, "level_c_observer", False):
        sidecar = project_path(
            runtime,
            attempt.parents[2] / "level-c-observations" / str(route) / attempt.name,
        )
        sidecar.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        env["EVO_PHASE6_LEVEL_C_OUTPUT"] = str(sidecar)
        env["EVO_PHASE6_LEVEL_C_PROJECT_ROOT"] = str(runtime)
    if getattr(args, "exposure_preflight", False):
        sidecar = project_path(
            runtime,
            attempt.parents[2] / "exposure-observations" / str(route) / attempt.name,
        )
        sidecar.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        env["EVO_PHASE6_LEVEL_C_OUTPUT"] = str(sidecar)
        env["EVO_PHASE6_LEVEL_C_PROJECT_ROOT"] = str(runtime)
        env["EVO_PHASE6_EXPOSURE_PREFLIGHT"] = "1"
    # Reuse the baseline wrapper and its checked-in probe with an explicit LEAD checkout.
    adapter = (
        "import run_carla_baseline as baseline; "
        "from phase6_frozen_inputs import baseline_main; baseline_main(baseline)"
    )
    command = [
        sys.executable,
        "-Bu",
        "-c",
        adapter,
        str(lead),
        str(route_xml),
        "--route",
        str(route),
        "--port",
        str(args.port),
        "--traffic-manager-port",
        str(args.tm_port),
        "--server-pid",
        str(args.server_pid),
        "--runs-dir",
        str(attempt),
        "--checkpoint-dir",
        str(checkpoint),
    ]
    with (attempt / "launcher.log").open("xb") as stream:
        if provenance is not None:
            require_current_runner(provenance)
        return subprocess.run(
            command,
            cwd=BASELINE.parent,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
        ).returncode


def check_server(runtime, args):
    if args.port == args.tm_port or not all(
        1 <= port <= 65535 for port in (args.port, args.tm_port)
    ):
        raise ValueError("Choose separate CARLA and Traffic Manager TCP ports")
    binary = runtime / "CARLA/sim/CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping"
    argv = Path(f"/proc/{args.server_pid}/cmdline").read_bytes().split(b"\0")
    if (
        Path(os.fsdecode(argv[0])).resolve() != binary
        or f"-world-port={args.port}".encode() not in argv
        or b"-quality-level=Epic" not in argv
    ):
        raise ValueError(
            "Dedicated server PID, world port or Epic quality differs from the request"
        )
    for argv in process_args():
        if any(
            b"leaderboard_evaluator.py" in arg or b"run_carla_baseline" in arg
            for arg in argv
        ):
            if any(
                left == b"--port" and right == str(args.port).encode()
                for left, right in zip(argv, argv[1:])
            ):
                raise ValueError(
                    "An evaluator is already using the requested CARLA port"
                )


def capture_options(args):
    return (
        getattr(args, "evidence_mode", None)
        or ("light" if getattr(args, "capture_phase6", False) else "baseline"),
        getattr(args, "full_reference", False),
    )


def tier_options(args):
    overview = getattr(args, "route_video", False)
    cameras = getattr(args, "six_camera_evidence", False)
    if cameras and capture_options(args)[0] != "full":
        raise ValueError("--six-camera-evidence requires --evidence-mode full")
    return overview, cameras


def level_c_capture_role(args, route_set, route_ids, dev10_ids):
    if not getattr(args, "level_c_observer", False):
        return None
    mode, reference = capture_options(args)
    overview, cameras = tier_options(args)
    if route_set == "dev10" and not reference:
        if (
            mode == "light"
            and not (overview or cameras)
            and set(route_ids) <= set(LEVEL_C_ROUTES)
        ):
            return LEVEL_C_TECHNICAL
        if mode == "full" and overview and cameras and route_ids == dev10_ids:
            return LEVEL_C_DEV10
    raise ValueError(
        "--level-c-observer requires technical light on 3255/26405 or the "
        "complete ordered Dev10 in full mode with route video and six-camera evidence"
    )


def build_plan(args, manifest, checked, route_set, route_ids):
    overview, cameras = tier_options(args)
    mode, reference = capture_options(args)
    plan = {
        "schema": manifest["schema"],
        "data_role": manifest["data_role"],
        "set": route_set,
        "route_ids": route_ids,
        "routes": [checked[route] for route in route_ids],
        "manifest_sha256": sha256(MANIFEST),
        "baseline_sha256": sha256(BASELINE),
        "probe_sha256": sha256(PROBE),
        "protocol": manifest["protocol"],
        "model": manifest["model"],
    }
    role = level_c_capture_role(
        args, route_set, route_ids, select_routes(manifest, "dev10", None)
    )
    if getattr(args, "exposure_preflight", False):
        if (
            route_set != "dev10"
            or not route_ids
            or not set(route_ids) <= exposure.ROUTES.keys()
            or (mode, reference, overview, cameras) != ("light", False, False, False)
            or role is not None
        ):
            raise ValueError(
                "--exposure-preflight requires technical light on 25378/17569/2091"
                " without other capture flags"
            )
        plan["phase6_exposure_preflight"] = exposure.selection()
    if role is not None:
        plan["phase6_level_c_observer"] = {
            "schema": LEVEL_C_SCHEMA,
            "sources": {
                name: sha256(PROBE.with_name(name)) for name in LEVEL_C_SOURCES
            },
            "role": role,
        }
    if mode != "baseline" or reference or overview or cameras:
        plan["phase6_observer"] = {
            "schema": "phase6/v0.1",
            "hooks_sha256": sha256(PROBE.with_name("phase6_hooks.py")),
            "records_sha256": sha256(PROBE.with_name("phase6_records.py")),
        }
    if mode == "full" or reference:
        plan["phase6_evidence"] = {
            "mode": mode,
            "full_reference": reference,
            "sources": {
                name: sha256(PROBE.with_name(name))
                for name in ("phase6_live.py", "phase6_evidence.py", "phase6_video.py")
            },
            "pyav_version": metadata.version("av"),
            "opencv_version": metadata.version("opencv-python"),
        }
    if overview or cameras:
        plan["phase6_video_tiers"] = {
            "mode": mode,
            "route_video": overview,
            "six_camera_evidence": cameras,
            "sources": {name: sha256(PROBE.with_name(name)) for name in TIER_SOURCES},
            "pyav_version": metadata.version("av"),
            "opencv_version": metadata.version("opencv-python"),
        }
    return plan


def execute(args, manifest, runtime, checked):
    tier_options(args)
    runs_root = project_path(runtime, runtime / "CARLA/runs")
    runs = project_path(runs_root, args.runs_dir)
    runs.mkdir(parents=True, exist_ok=True)
    run_id = args.resume or uuid4().hex
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid run ID")
    run = project_path(runs, runs / run_id)
    lock_path = project_path(runs_root, runs_root / f".phase6-port-{args.port}.lock")
    with lock(lock_path):
        check_server(runtime, args)
        provenance = current_runner_provenance()
        runner_lock = run / RUNNER_LOCK
        if args.resume:
            saved = read_json(project_path(run, run / "run.json"))
            if "phase6_runner" not in saved or not runner_lock.is_file():
                raise ValueError(
                    "Resume requires phase6_runner and .phase6-runner.json; "
                    "use the exact archived Runner for historical Runs"
                )
            if (
                runner_lock.is_symlink()
                or read_json(runner_lock) != saved["phase6_runner"]
            ):
                raise ValueError(
                    "Saved Phase 6 Runner provenance differs from the Run lock"
                )
            if saved["phase6_runner"] != provenance:
                raise ValueError("Resume Phase 6 Runner commit or source mismatch")
            route_set = args.set or saved["set"]
            route_ids = select_routes(
                manifest,
                route_set,
                args.route if args.route is not None else saved["route_ids"],
            )
        else:
            route_set = args.set or "dev10"
            route_ids = select_routes(manifest, route_set, args.route)
            if args.reevaluate is not None:
                raise ValueError("Reevaluation requires --resume")
        plan = build_plan(args, manifest, checked, route_set, route_ids) | {
            "run_id": run_id,
            "phase6_runner": provenance,
        }
        inputs = FrozenInputs(run, plan)
        if args.resume:
            if plan != {
                key: value for key, value in saved.items() if key != "started_at"
            }:
                raise ValueError("Resume differs from the frozen run plan")
        else:
            run.mkdir(mode=0o700)
            write_json(runner_lock, provenance)
            write_json(run / "run.json", plan | {"started_at": utc_now()})
        with lock(project_path(run, run / ".lock")):
            if inputs.available:
                inputs.verify()
            pending = attempt_plan(run, route_ids, inputs, args.reevaluate)
            print(
                json.dumps({"run_id": run_id, "pending": [row[0] for row in pending]}),
                flush=True,
            )
            if pending and inputs.anchor is None:
                sources = {
                    CHECKPOINT / WEIGHT: runtime / MODEL / WEIGHT,
                    CHECKPOINT / CONFIG: runtime / MODEL / CONFIG,
                    **{
                        ROUTE_XMLS / f"{route}.xml": runtime
                        / "TFv6/lead"
                        / ROUTES
                        / f"{route}.xml"
                        for route in route_ids
                    },
                }
                inputs.prepare(
                    {
                        name: project_path(runtime, path)
                        for name, path in sources.items()
                    }
                )
            states = []
            for route, folder, prior in pending:
                require_current_runner(provenance)
                state = run_attempt(
                    run_id,
                    route,
                    folder,
                    prior,
                    inputs,
                    lambda r, a: launch_baseline(
                        runtime, r, a, args, inputs=inputs, provenance=provenance
                    ),
                )
                states.append(state)
                if "input_error" in state:
                    break
            print(json.dumps({"run_id": run_id, "attempts": states}), flush=True)
            return int(any(item["state"] == "infrastructure_error" for item in states))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--official-xml", type=Path, required=True)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("validate")
    for mode in ("plan", "run"):
        cli = sub.add_parser(mode)
        cli.add_argument("--set", choices=("dev10", "set_a"))
        cli.add_argument("--route", type=int, action="append")
        if mode == "run":
            cli.add_argument("--runs-dir", type=Path, required=True)
            cli.add_argument("--port", type=int, required=True)
            cli.add_argument("--tm-port", type=int, required=True)
            cli.add_argument("--server-pid", type=int, required=True)
            cli.add_argument("--resume")
            cli.add_argument("--reevaluate", type=int)
        modes = cli.add_mutually_exclusive_group()
        modes.add_argument(
            "--capture-phase6",
            action="store_true",
            help="Compatibility alias for --evidence-mode light",
        )
        modes.add_argument(
            "--evidence-mode",
            choices=("baseline", "light", "full"),
            help="Baseline, light Phase 6 records, or full trigger clips (default: baseline)",
        )
        cli.add_argument(
            "--full-reference",
            action="store_true",
            help="Also retain one camera at every consumed evaluator tick, independently of clip mode",
        )
        cli.add_argument(
            "--route-video",
            action="store_true",
            help="Retain the sparse six-camera route overview",
        )
        cli.add_argument(
            "--six-camera-evidence",
            action="store_true",
            help="Retain native-size six-camera evidence in full-mode event windows",
        )
        cli.add_argument(
            "--level-c-observer",
            action="store_true",
            help="Record the separate Level C sidecar on technical light or complete Dev10 full Runs",
        )
        cli.add_argument(
            "--exposure-preflight",
            action="store_true",
            help="Select the independent Level C native technical capture on 25378/17569/2091",
        )
    args = parser.parse_args()
    try:
        runtime = args.runtime_root.resolve(strict=True)
        manifest = read_json(MANIFEST)
        checked = validate(
            manifest,
            runtime,
            args.official_xml,
            resume=args.mode == "run" and bool(args.resume),
        )
        if args.mode == "run":
            return execute(args, manifest, runtime, checked)
        if args.mode == "plan":
            route_set = args.set or "dev10"
            route_ids = select_routes(manifest, route_set, args.route)
            plan = build_plan(args, manifest, checked, route_set, route_ids)
            if "phase6_observer" not in plan:
                plan = {key: plan[key] for key in ("set", "data_role", "routes")}
            print(
                json.dumps(
                    plan,
                    indent=2,
                )
            )
        else:
            print(
                json.dumps(
                    {
                        "manifest_sha256": sha256(MANIFEST),
                        "protocol": manifest["protocol"],
                        "model": manifest["model"],
                        "routes": list(checked.values()),
                    },
                    indent=2,
                )
            )
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ElementTree.ParseError,
        metadata.PackageNotFoundError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
