"""Build descriptive §84 statistics from the sealed first Dev10 evaluation and pinned inventory."""

from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from hashlib import sha256
from io import StringIO
import json
from math import hypot, isclose
from statistics import mean, median, quantiles, stdev
import tarfile

from phase6_evaluation_overview import DEV10_ROUTES, OFFICIAL, read_attempt, sealed_json
from phase6_failure_queue import INFRACTIONS, official_signal_matches
from phase6_ingest import INCOMING, TRANSFER_ROOT, directory, json_object, read_file, require
from phase6_lead_retrieval import LEAD, SOURCES as LEAD_SOURCES, VIEWS, verified_details
from phase6_level_c_technical import canonical_event_source
from phase6_live import source_file, verified_artifact
from phase6_live_records import rows
from phase6_native_capture import DEV10_STORE
from phase6_sim_export_check import STREAM_PATHS, rows as journal_rows
from phase6_timeseries import same_clock, vector

BATCH = "1a4acb88a2b04754a824676e87f5f20f"
EDGES = (0, 2.5, 5, 7.5, 10, 15)
MANAGER = TRANSFER_ROOT / "reference/manager-dev10-first-descriptive-v01"
REFERENCE = TRANSFER_ROOT / "reference"
TRAIN = REFERENCE / "train-real-failure-retrieval-v01"
COVERAGE = TRANSFER_ROOT / "live-pilot/w4-dev10-close-proof"
DESCRIPTIVE_SHA = "97f2255643c4eb4e2f407fcde59fdc65ea409f6a081db0686830fb624f41381a"
ACTIVATION_SHA = "a647d766f06bf12575ef50a700bd94683c5385c6d13857059507443ccb10038d"
COVERAGE_SHA = "711d001bb9764df890a7ba963b3343ff643f2281515c6347ab6c353ec6641f7a"
RETRIEVAL_SUMS = "8ec2cf1619dc552ef440cff469123a7eb3c23c65a4f1ca0f30b08c0d9a8bd6aa"
OFFICIAL_EVENTS = STREAM_PATHS["official_events"]
OBSERVATIONS = STREAM_PATHS["observations"]
SIGNALS = "phase6-evidence/signals.jsonl"


def pinned(root, name, expected):
    with directory(root) as fd:
        raw = read_file(fd, name)
    require(sha256(raw).hexdigest() == expected, f"독립 인계 해시가 다릅니다. {name}")
    return raw


def histogram(values):
    counts = Counter(bisect_right(EDGES, value) - 1 for value in values)
    return [counts[index] for index in range(len(EDGES))]


def summarize(values):
    if not values:
        return {"n": 0, "median": None, "hist": histogram([])}
    lower, _, upper = quantiles(values, n=4, method="inclusive") if len(values) > 1 else (values[0],) * 3
    return {"n": len(values), "mean": mean(values), "sample_sd": stdev(values) if len(values) > 1 else None,
            "min": min(values), "p25": lower, "median": median(values), "p75": upper, "iqr": upper - lower,
            "max": max(values), "hist": histogram(values)}


def matching_summary(observed, expected):
    return all(isclose(value, expected[key], rel_tol=1e-10, abs_tol=1e-10) if isinstance(value, float)
               else value == expected[key] for key, value in observed.items())


def check_delivered_sources(attempt, delivered):
    route_attempt = f"{attempt.route}-{attempt.identity[1]}"
    for name in (OBSERVATIONS, OFFICIAL_EVENTS, OFFICIAL):
        basename = name.rsplit("/", 1)[-1]
        expected, = (digest for path, digest in delivered.items() if path.replace("\\", "/").endswith(f"/{route_attempt}/{basename}"))
        require(attempt.seal.files[name]["sha256"] == expected, "독립 인계와 원본 파일 해시가 다릅니다.")


def observed_speeds(attempt):
    result, missing, clocks = {}, Counter(), {}
    path = verified_artifact(attempt.folder, attempt.receipt, OBSERVATIONS)
    for row in rows(path, attempt.seal.scope):
        frame = row["world_frame"]
        require(frame not in clocks, "중복 원본 관측 World Frame")
        clocks[frame] = row
        velocity = (row.get("ego_pose") or {}).get("snapshot_velocity") or {}
        if row["observation_state"] != "observed" or not same_clock(velocity, row):
            missing["not_fresh_or_clock_mismatch"] += 1
        elif (velocity.get("coordinate_frame") != "carla_world" or velocity.get("unit") != "m/s"
              or velocity.get("source") != "CARLA WorldSnapshot.find(ego_actor_id).get_velocity()"
              or not vector(velocity.get("xyz_mps"))):
            missing["velocity_unavailable_or_unaligned"] += 1
        else:
            result[frame] = hypot(*velocity["xyz_mps"])
    return result, dict(missing), clocks


def activation(attempt, expected, clocks, events):
    run, physical = attempt.identity
    root = INCOMING / ("w4-dev10-3514-context" if attempt.route == 3514 else f"w4-dev10-context-{run}-{physical}")
    names = {expected["handoff"]["name"]: expected["handoff"], **expected["streams"]}
    with directory(root) as fd, source_file(fd, "level-c-and-sim-handoff.tar.gz") as (stream, info):
        require(0 < info.st_size <= 16*1024**2, "Level C 전송 크기 제한을 벗어났습니다.")
        with tarfile.open(fileobj=stream, mode="r|gz") as archive:
            contents = read_activation_members(archive, names)
    status = json.loads(contents["status.json"])
    require(status["state"] == expected["journal_state"] and status["issues"] == expected["issues"], "Level C 상태 불일치")
    return count_activation(attempt.seal.scope, expected, status, contents["level-c-observations.jsonl"], clocks, events)


def read_activation_members(archive, names):
    contents = {}
    for member in archive:
        require(member.isfile() and member.name in names and member.name not in contents and 0 < member.size <= 16*1024**2,
                "Level C 인계 항목이 다릅니다.")
        with archive.extractfile(member) as stream:
            raw = stream.read(member.size + 1)
        spec = names[member.name]
        require(len(raw) == member.size == spec.get("size_bytes", member.size) and sha256(raw).hexdigest() == spec["sha256"],
                "Level C 원본 해시가 다릅니다.")
        contents[member.name] = raw
    require(contents.keys() == names.keys(), "Level C 원본 파일이 일부 없습니다.")
    return contents


def count_activation(scope, expected, status, journal, clocks, events):
    worlds, active, links = set(), [], set()
    for raw in journal.splitlines():
        row = json.loads(raw)
        require(all(row[k] == v for k, v in scope.items()) and row["final_statistics_eligible"] is False,
                "다른 평가에서 들어온 Level C 행")
        if row["kind"] == "world_sample":
            frame = row["world_frame"]
            require(frame not in worlds and same_clock(row, clocks[frame]), "Level C 관측 시계 또는 World Frame 중복")
            worlds.add(frame)
            require(all(item.get("ego_exposed") is None and item.get("scenario_success") is None for item in row["scenarios"]),
                    "미확정 노출 또는 시나리오 결과가 확정으로 바뀌었습니다.")
            if any(item.get("route_active") is True for item in row["scenarios"]):
                active.append({"world_frame": frame, "route_time_us": row["route_time_us"]})
        else:
            key = row["event_id"], row["revision"]
            require(row["kind"] == "official_event_link" and key not in links
                    and row["original"] == canonical_event_source(events[key]), "Level C 공식 사건 연결이 다릅니다.")
            links.add(key)
    require(len(worlds) == expected["world_frames_observed"] and len(active) == expected["world_frames_with_native_active_flag"]
            and [active[0], active[-1]] == expected["first_and_last_active_sample"] and expected["confirmed_ego_exposure"] is None
            and expected["confirmed_scenario_outcome"] is None and expected["scenario_failure_rate"] is None,
            "Level C 관측 요약이 원본과 다릅니다.")
    return {"world_frames": len(worlds), "active_world_frames": len(active), "event_link_rows": len(links), "state": status["state"]}


def retrieval(failures):
    sums = pinned(TRAIN, "SHA256SUMS", RETRIEVAL_SUMS)
    hashes = {name: digest for digest, name in (row.split("  ") for row in sums.decode().splitlines())}
    require(set(hashes) == {"manifest.json", "real-failure-retrieval.json", "retrieval-candidates.csv"}, "TRAIN 수신 항목 불일치")
    manifest, data = (json_object(pinned(TRAIN, name, hashes[name])) for name in ("manifest.json", "real-failure-retrieval.json"))
    flat = list(csv.DictReader(StringIO(pinned(TRAIN, "retrieval-candidates.csv", hashes["retrieval-candidates.csv"]).decode())))
    require(manifest["dataset_revision"] == data["dataset_revision"] == LEAD and manifest["candidate_rows"] == len(flat)
            == len(data["candidates"]) == 10 and data["new_download_bytes"] == 0, "TRAIN 고정 목록 및 표본 수 불일치")
    sources = {}
    for key, (path, digest) in LEAD_SOURCES.items():
        folder, name = path.split("/")
        sources[key] = pinned(REFERENCE / folder, name, digest)
    details = verified_details(data, sources)
    output = []
    for item, csv_row, detail in zip(data["candidates"], flat, details, strict=True):
        route = int(item["route_id"])
        event, = failures[route]
        require((item["official_event_id"], item["official_event_type"], item["official_actor_id"]) ==
                (event["event_id"], event["event_type"], event["actor_id"])
                and (item["planned_town"], item["planned_type"]) == DEV10_ROUTES[route][:2],
                "TRAIN 후보와 실제 원본 사건 또는 예정 유형이 다릅니다.")
        town, all_towns = (item[name]["logical_union"] for name in ("same_town", "all_towns"))
        require(all(csv_row[key] == str(item[key]) for key in ("route_id", "official_event_id", "retrieval_stage", "candidate_type"))
                and int(csv_row["same_town_logical_union"]) == town and int(csv_row["all_towns_logical_union"]) == all_towns
                and csv_row["sample_logical_key"] == (item["sample_logical_key"] or "null")
                and csv_row["sample_inspection"] == item["sample_inspection"]
                and int(csv_row["checked_observation_anchors"]) == item["checked_observation_anchors"]
                and all(csv_row[f"sample_{view}_path"] == (item["sample_view_paths"].get(view) or "null") for view in VIEWS)
                and all(item[key] is None for key in ("actual_analogous_exposure", "training_eligibility", "dev10_nonoverlap",
                                                      "event_reference_time_us", "distance_range_m", "speed_range_mps")),
                "TRAIN JSON·CSV 수치 또는 미확정 근거 상태 불일치")
        require(item["retrieval_stage"] != "exact_type" or town == all_towns == 0, "정확 유형 가용 수 불일치")
        output.append({"route": route, "event_id": event["event_id"], "stage": item["retrieval_stage"], "type": item["candidate_type"],
                       "town_logs": town, "all_town_logs": all_towns, "support": item["supported_context"],
                       "limitation": item["evidence_limit"], "exposure": None, "training_eligible": None, **detail})
    return output


def report(store):
    require(store.root == DEV10_STORE, "최초 공식 Dev10 저장소가 필요합니다.")
    descriptive = json_object(pinned(MANAGER, "manager-dev10-first-descriptive.json", DESCRIPTIVE_SHA))
    native = json_object(pinned(MANAGER, "manager-dev10-first-native-activation.json", ACTIVATION_SHA))
    coverage = json_object(pinned(COVERAGE, "coverage-dev10-final.json", COVERAGE_SHA))
    require(descriptive["evaluation_batch_id"] == native["evaluation_batch_id"] == BATCH and descriptive["dataset_revision"] == LEAD
            and native["source_descriptive_review_sha256"] == DESCRIPTIVE_SHA and descriptive["histogram_mps_inclusive_lower_edges"] == list(EDGES),
            "공식 평가 통계 인계가 다릅니다.")
    by_route = {row["route"]: row for row in coverage["rows"]}
    items = store.listing(0, 20)
    require(len(items["attempts"]) == items["total"] == len(DEV10_ROUTES) == 10, "검증된 최초 공식 10개가 필요합니다.")
    output, failures, route_medians, cross = {}, {}, defaultdict(list), []
    for item in items["attempts"]:
        route = item["route_id"]
        require(route not in output and item["evaluation_cohort"] == "dev10_first_capture" and item["evaluation_batch_id"] == BATCH,
                "공식 최초 Attempt 구획이 다릅니다.")
        attempt = read_attempt(store, item["evaluation_run_id"], item["attempt_id"])
        target = descriptive["routes"][str(route)]
        level = native["routes"][str(route)]
        avail = by_route[route]
        require((target["attempt_id"], target["seal_sha256"]) == (attempt.identity[1], attempt.seal.digest)
                and (level["evaluation_run_id"], level["source_attempt_id"], level["seal_sha256"]) == (*attempt.identity, attempt.seal.digest)
                and avail["official_attempt_sha256"] == attempt.seal.digest and DEV10_ROUTES[route][:2] == (target["planned_town"], target["planned_scenario"]),
                "다른 봉인 또는 예정 시나리오를 결합할 수 없습니다.")
        check_delivered_sources(attempt, descriptive["inputs_sha256"])
        raw, = sealed_json(attempt.seal, attempt.receipt, attempt.folder, OFFICIAL)["_checkpoint"]["records"]
        official = attempt.official()
        require((official is None and attempt.state == "infrastructure_error") or official == raw, "공식 원본 결과가 다릅니다.")
        blockers = {key for key in INFRACTIONS.values() if raw["infractions"][key]}
        verdict = ("FAILURE" if blockers or raw["scores"]["score_route"] != 100 else "SUCCESS") if official else "EXECUTION_ERROR"
        require(verdict == target["official_state"] == level["official_route_verdict"] and raw["weather_id"] == target["weather_id"]
                and (official["scores"] if official else None) == target["score"], "공식 판정 또는 관측 Weather ID 불일치")
        speeds, missing, clocks = observed_speeds(attempt)
        speed = summarize(list(speeds.values()))
        expected = {**target["ego_speed_mps"], "hist": target["speed_hist_by_frame"]}
        require(len(clocks) == target["observed_frame_rows"] and matching_summary(speed, expected) and missing == target["speed_missing"],
                f"원본 Route 속도 요약 불일치 {route}")
        if official:
            route_medians[verdict].append(speed["median"])
        events = {(row["event_id"], row["revision"]): row for row in rows(
            verified_artifact(attempt.folder, attempt.receipt, OFFICIAL_EVENTS), attempt.seal.scope)}
        evidence = activation(attempt, level, clocks, events)
        signals = list(journal_rows(verified_artifact(attempt.folder, attempt.receipt, SIGNALS))) if SIGNALS in attempt.seal.files else []
        if official and blockers:
            matched = []
            for check in target["matched_failure_events"]:
                event = max((row for row in events.values() if row["event_id"] == check["event_id"]), key=lambda row: row["revision"])
                require(event["event_type"] == check["event_type"] and event["actor_id"] == check["native_actor_id"]
                        and event["occurred_world_frame"] == check["occurred_world_frame"]
                        and event["first_seen_world_frame"] == check["first_seen_world_frame"]
                        and event["payload"]["message"] in raw["infractions"][INFRACTIONS[event["event_type"]]]
                        and any(s["level"] == "A" and s["phase"] == "detected" and s["event_id"] == event["event_id"]
                                and official_signal_matches(event, s) for s in signals), "공식 실패와 Level A 탐지 연결이 다릅니다.")
                matched.append(event)
            failures[route] = matched
        cross.append({"scenario": target["planned_scenario"], "weather_id": raw["weather_id"], verdict: 1})
        output[route] = {"route": route, "verdict": verdict, "scenario": target["planned_scenario"], "weather_id": raw["weather_id"],
                         "score": target["score"], "evidence_partial": attempt.has_evidence_gap,
                         "speed": speed, "frames": len(clocks), "speed_missing": sum(missing.values()), "activation": evidence,
                         "lead_available": [avail["planned_town_available_logical_logs"], avail["all_towns_available_logical_logs"]]}
    scenarios = sorted(cross, key=lambda row: (row["scenario"], row["weather_id"]))
    require(scenarios == descriptive["conditional_official_route_counts_by_scenario_weather"], "시나리오·Weather 교차표 차이")
    comparisons = {status: summarize(values) for status, values in route_medians.items()}
    require(all(matching_summary(value, descriptive["valid_route_median_speed_by_verdict"][status]) for status, value in comparisons.items()),
            "성공·실패별 Route 중위 속도 분포가 다릅니다.")
    counts = dict(Counter(row["verdict"] for row in output.values()))
    totals = {key: sum(row["activation"][key] for row in output.values()) for key in ("world_frames", "active_world_frames", "event_link_rows")}
    require(counts == descriptive["route_counts"] and tuple(totals.values()) == tuple(native["counts"][key]
            for key in ("world_rows", "active_world_rows", "official_event_link_rows")), "공식 분모 및 원본 행 합계 차이")
    unknown = {"valid_ego_exposure": "동일 시나리오에서 유효한 Ego 상호작용과 결과가 확정되지 않았습니다.",
               "lead_training_eligible": "공식 split, 적격 명부 및 Dev10·홀드아웃 제외가 확인되지 않았습니다.",
               "independent_reference_performance": "사전에 고정된 비교 정책과 독립 연구자 참조가 없습니다."}
    return {"batch": BATCH, "route_counts": counts, "route_total": len(output), "ego_speed_bin_edges_mps": list(EDGES),
            "route_median_speed": comparisons, "scenario_weather": scenarios, "routes": list(output.values()),
            "activation": totals, "candidates": retrieval(failures),
            "evidence_counts": dict(Counter("partial" if row["evidence_partial"] else "complete" for row in output.values())),
            "failure_counts": dict(Counter(event["event_type"] for group in failures.values() for event in group)),
            "unknown": {key: {"value": None, "reason": reason} for key, reason in unknown.items()}}
