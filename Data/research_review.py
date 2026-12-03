"""Research review projections and decisions over the Phase 5.1 audit contract."""

from collections import Counter
from hashlib import sha256 as digest
import json

from integrity import ANCHOR_US
from raw import confined, sha256, verify
from store import POLICY, dumps, now

JUDGMENTS = {
    "normal": "정상적인 Expert 행동",
    "pedestrian_yield": "정상적인 보행자 양보",
    "obstacle_avoidance": "정상적인 장애물 회피",
    "appropriate_stop": "적절한 감속 및 정차",
    "normal_restart": "정상적인 재출발",
    "abnormal_expert": "비정상적인 Expert 행동",
    "sensor_simulator": "센서 또는 시뮬레이터 이상",
    "poor_quality": "학습 데이터 품질 부족",
    "defer": "판단 보류",
    "other": "기타",
}
ACCEPTED = {"normal", "pedestrian_yield", "obstacle_avoidance", "appropriate_stop", "normal_restart"}
METRICS = {
    "acceleration_mps2": ("급가속", "실제 속도와 Throttle이 함께 증가하는지, 재출발 맥락인지 확인하세요."),
    "deceleration_mps2": ("급감속", "Brake, 목표 속도, 선행차와 보행자를 함께 확인하세요."),
    "jerk_mps3": ("높은 Jerk", "앞뒤 영상과 가속도 변화를 대조해 조작 급변이나 물리 이상을 확인하세요."),
    "lateral_acceleration_mps2": ("높은 횡가속도", "곡률과 차선 변경, 주변 장애물을 확인하세요."),
    "tracked_clearance_m": ("안전거리 경고", "동일 높이의 실제 차량과 지도상 정적 객체를 구분하세요."),
    "headway_seconds": ("차간 시간 경고", "같은 차선의 선행차와 간격이 줄어드는 경위를 확인하세요."),
    "ttc_seconds": ("TTC 경고", "관련 Actor가 같은 차선인지, Expert가 감속하는지 확인하세요."),
    "stopped_seconds": ("장시간 정차", "정차 원인과 정차 뒤 재출발 근거를 확인하세요."),
    "tracking_error_m": ("경로 이탈", "공식 경로, Expert 수정 경로와 실제 궤적을 비교하세요."),
    "scenario_seconds": ("시나리오 장기화", "발생 시점과 해결 근거를 순서대로 확인하세요."),
    "scenario": ("시나리오 근거", "발생한 상호작용과 해결 근거를 영상에서 대조하세요."),
    "integrity.image": ("영상 또는 센서 이상", "동일 시각의 카메라를 비교해 누락, 반복 또는 왜곡을 확인하세요."),
    "integrity.anchor": ("센서 정합 오류", "문제 유형과 카메라를 확인하세요. 해당 화면은 승인할 수 없습니다."),
    "training.sample": ("정답 품질 경고", "동일 Scene·View에서 전문가 경로와 정답 유효성을 대조하세요."),
}
RANK = {"FAIL": 0, "NOT TESTED": 1, "REVIEW": 2, "PASS": 3}


def warning(rule, item=None, row=None, metric=None):
    item = item or {}
    metric = metric or item.get("metric") or rule["rule_id"]
    peak = item.get("time_us", row["anchor_us"] if row else None)
    start, end = item.get("start_us", peak), item.get("end_us", peak)
    label, instruction = METRICS.get(metric, (
        "자동 검사 근거", "자동 검사 결과와 공식 평가 근거를 대조해 이 주행을 검토하세요."
    ))
    actors = item.get("actor_ids") or ([item["actor_id"]] if item.get("actor_id") is not None else [])
    return {
        "rule": rule["rule_id"], "metric": metric, "status": item.get("status", rule["status"]),
        "title": label, "instruction": instruction, "reason": item.get("reason") or rule.get("reason"),
        "peak_us": peak, "start_us": start, "end_us": end, "actors": actors,
        "value": item.get("value", item.get("state", rule.get("observed"))),
        "threshold": item.get("threshold", rule.get("expected")),
        "evidence": item or rule.get("evidence"), "view": row["view"] if row else None,
        "scene_ids": [row["id"]] if row else [],
    }


def motion_findings(rule, intervals):
    """Merge recurring warnings with the same metric and actor, retaining the worst actual sample."""
    lower_is_worse = {"deceleration_mps2", "tracked_clearance_m", "ttc_seconds", "headway_seconds"}
    previous, output = {}, []
    for entry in sorted(intervals, key=lambda item: item["start_us"]):
        item = warning(rule, entry)
        key = (item["metric"], tuple(map(str, item["actors"])), item["status"])
        index = previous.get(key)
        if index is None or item["start_us"] - output[index]["end_us"] > 500_000:
            previous[key] = len(output)
            output.append(item)
            continue
        earlier = output[index]
        choose_peak = min if item["metric"] in lower_is_worse else max
        peak = choose_peak((earlier, item), key=lambda row: row["value"])
        output[index] = {
            **peak, "start_us": earlier["start_us"], "end_us": max(earlier["end_us"], item["end_us"]),
        }
    return output


def event_queue(report, audit=(), quality_hash=None):
    warnings = []
    for rule in report["episode_checks"]:
        observed = rule.get("observed")
        observed = observed if isinstance(observed, dict) else {}
        if rule["rule_id"].endswith(".motion"):
            warnings.extend(motion_findings(rule, observed.get("intervals", [])))
        elif rule["rule_id"].startswith("scenario"):
            for item in observed.get("events", []):
                if item.get("state") in ("TRIGGERED", "INTERACTION_OBSERVED", "RESOLVED"):
                    warnings.append(warning(rule, {**item, "status": "PASS"}, metric="scenario"))
            if rule["status"] != "PASS":
                warnings.append(warning(rule, metric="scenario"))
        elif rule["status"] != "PASS":
            warnings.append(warning(rule))
    if not any(item["rule"] == "expert.motion" for item in warnings):
        warnings.extend(motion_findings(
            {"rule_id": "expert.motion", "status": "REVIEW"},
            report.get("review_intervals", []),
        ))
    previous = {}
    for row in sorted(report["scenes"], key=lambda item: (item["anchor_us"], item["view"])):
        for rule in row["checks"]:
            if rule["status"] == "PASS" or rule["rule_id"] == "expert.motion_interval":
                continue
            if row["structural_exclusion"] and rule["rule_id"] == "training.sample":
                continue
            item = warning(rule, row=row)
            key = (item["rule"], item["status"], item["view"], item["reason"],
                   dumps(item["value"]) if item["rule"] != "training.sample" else None)
            prior = previous.get(key)
            if prior and item["start_us"] - prior["end_us"] <= ANCHOR_US:
                prior["end_us"] = item["end_us"]
                prior["scene_ids"].extend(item["scene_ids"])
            else:
                warnings.append(item)
                previous[key] = item

    timed = sorted((w for w in warnings if w["start_us"] is not None),
                   key=lambda w: (w["start_us"], w["end_us"], RANK[w["status"]]))
    clusters = []
    for item in timed:
        if clusters and item["start_us"] <= clusters[-1][0]:
            end, members = clusters[-1]
            clusters[-1] = (max(end, item["end_us"]), [*members, item])
        else:
            clusters.append((item["end_us"], [item]))
    clusters.extend((None, [item]) for item in warnings if item["start_us"] is None)

    recorded, verdicts = {}, {}
    for item in sorted(audit, key=lambda row: row["revision"]):
        if item["kind"] == "event" and item["quality_hash"] == quality_hash:
            note = json.loads(item["payload"])
            by_scene = recorded.setdefault(note["event"], {})
            verdict = note.get("verdict")
            if verdict in ("approve", "reject"):
                verdicts[note["event"]] = {"verdict": verdict, "judgment": note["judgment"],
                                           "revision": item["revision"]}
            judgment = "normal" if verdict == "approve" else "poor_quality" if verdict == "reject" else note["judgment"]
            by_scene.update(dict.fromkeys(note["scene_ids"], judgment))
    events = []
    for end, items in clusters:
        peak = min(items, key=lambda w: (RANK[w["status"]], w["peak_us"] or 0))
        key = digest(dumps(items).encode()).hexdigest()[:24]
        required = set()
        affected = set()
        for item in items:
            matched = set(item["scene_ids"]) or {
                row["id"] for row in report["scenes"]
                if item["start_us"] is None or
                item["start_us"] - ANCHOR_US // 2 <= row["anchor_us"] <= item["end_us"] + ANCHOR_US // 2
            }
            affected.update(matched)
            if item["status"] == "REVIEW":
                required.update(matched)
        decisions = recorded.get(key, {})
        unresolved = required - {scene for scene, decision in decisions.items() if decision in ACCEPTED}
        pending = affected - {scene for scene, decision in decisions.items() if decision != "defer"}
        events.append({
            "id": key, "status": peak["status"], "peak_us": peak["peak_us"],
            "start_us": items[0]["start_us"], "end_us": end, "findings": items,
            "scene_ids": sorted(affected), "required": sorted(required),
            "unresolved": sorted(unresolved), "decision": verdicts.get(key),
            "pending": len(pending), "reviewed": len(affected) - len(pending),
        })
    return sorted(events, key=lambda e: (not bool(e["pending"]), RANK[e["status"]], e["start_us"] is None, e["start_us"] or 0))


def scope_for(report, body):
    kind = body.get("kind")
    rows = report["scenes"]
    identity = body.get("scene")
    selected = next((row for row in rows if row["id"] == identity), None)
    bounds = {}
    if kind == "episode":
        target = report["episode_id"]
    elif kind == "interval":
        start, stop = body.get("start_us"), body.get("end_us")
        if type(start) is not int or type(stop) is not int or not 0 <= start <= stop:
            raise ValueError("유효한 구간 시작 시각과 종료 시각을 입력하세요.")
        target = f"{start}-{stop}"
        bounds = {"start_us": start, "end_us": stop}
        rows = [row for row in rows if start <= row["anchor_us"] <= stop]
    elif kind in ("scene", "anchor") and selected:
        target = selected["id"] if kind == "scene" else str(selected["anchor_us"])
        rows = [selected] if kind == "scene" else [row for row in rows if row["anchor_us"] == selected["anchor_us"]]
    else:
        raise ValueError("현재 품질 보고서에서 검수 범위를 선택하세요.")
    if not rows:
        raise ValueError("선택 범위에 기록된 Scene·View가 없습니다.")
    return kind, target, rows, bounds


def approval_rows(repo, report, rows, events, decisions, action, kind):
    unresolved = {identity for event in events for identity in event["unresolved"]}
    if action == "prepare":
        unresolved.update(identity for event in events
                          if (event["decision"] or {}).get("verdict") != "approve"
                          for identity in event["required"])
    candidates = []
    blocked = Counter()
    if report["policy_sha256"] != sha256(POLICY):
        blocked["품질 정책 변경으로 재검사 필요"] = len(rows)
        return candidates, blocked
    for row in rows:
        identity = row["id"]
        exclusion = repo.exclusion(report, row, decisions)
        if report["episode_status"] not in ("PASS", "REVIEW"):
            blocked["주행 필수 품질 조건 미충족"] += 1
        elif row["structural_exclusion"] or row["status"] not in ("PASS", "REVIEW"):
            blocked["화면 필수 품질 조건 미충족"] += 1
        elif exclusion and (kind != "scene" or repo.exclusion(
            report, row, {key: value for key, value in decisions.items() if key != ("scene", identity)}
        )):
            blocked["기존 제외 적용 중"] += 1
        elif identity in unresolved:
            blocked["아직 확인하지 않은 검수 근거"] += 1
        elif action == "approve_pass" and row["status"] != "PASS":
            blocked["통과 화면만 일괄 승인"] += 1
        else:
            candidates.append(row)
    return candidates, blocked


def clip_decision(repo, db, collection, purpose, reviewer, body, report, quality_hash):
    verdict = body.get("action").removeprefix("clip_")
    judgment = body.get("judgment")
    comment = body.get("comment", "")
    allowed = ACCEPTED | {"other"} if verdict == "approve" else {
        "abnormal_expert", "sensor_simulator", "poor_quality", "other"
    }
    if not isinstance(judgment, str) or judgment not in allowed or not isinstance(comment, str) or len(comment) > 1200:
        raise ValueError("선택한 판정에 맞는 사유를 선택하세요.")
    if judgment == "other" and not comment.strip():
        raise ValueError("기타를 선택했으면 구체적인 설명을 입력하세요.")
    decisions = repo.actions(db, collection, purpose)
    queue = event_queue(report, decisions.values(), quality_hash)
    event = next((item for item in queue if item["id"] == body.get("event")), None)
    if not event or not event["scene_ids"] or event["status"] == "PASS":
        raise ValueError("검토가 필요한 클립을 선택하세요.")
    if verdict == "approve":
        repo.require_quality(report["episode_status"], JUDGMENTS[judgment])
        repo.require_quality(event["status"], JUDGMENTS[judgment])
        if report["policy_sha256"] != sha256(POLICY):
            raise ValueError("품질 정책이 바뀌었습니다. 다시 검사한 뒤 검수하세요.")
        if not any(row["id"] in event["scene_ids"] and not row["structural_exclusion"]
                   and row["status"] in ("PASS", "REVIEW") for row in report["scenes"]):
            raise ValueError("이 클립에 승인할 수 있는 화면이 없습니다.")
    evidence = [
        {key: item[key] for key in ("metric", "start_us", "end_us", "peak_us", "value", "threshold", "actors")}
        for item in event["findings"]
    ]
    evidence_labels = []
    for finding in event["findings"]:
        text = finding["title"]
        if isinstance(finding["value"], (int, float)):
            text += f' 측정 {finding["value"]:.3g}, 기준 {finding["threshold"]}'
        evidence_labels.append(text)
    reason = " / ".join(part for part in (
        "클립 승인" if verdict == "approve" else "클립 거절", JUDGMENTS[judgment],
        comment.strip(), ", ".join(evidence_labels)[:1200]
    ) if part)
    payload = {"event": event["id"], "verdict": verdict, "judgment": judgment,
               "scene_ids": event["scene_ids"], "evidence": evidence}

    def add(kind, target, action, data):
        db.execute("INSERT INTO audit VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            collection, target, kind, action, reason, reviewer, purpose, quality_hash, dumps(data), now()
        ))

    add("event", f'{event["id"]}/clip', "annotate", payload)
    # Rejected clips use the existing scene exclusion contract. Release only
    # exclusions owned by clip decisions, and only when no rejected clip overlaps.
    if verdict == "reject":
        rejected = set(event["scene_ids"])
    else:
        current_notes = repo.actions(db, collection, purpose).values()
        rejected = {ident for item in event_queue(report, current_notes, quality_hash)
                    if (item["decision"] or {}).get("verdict") == "reject"
                    for ident in item["scene_ids"]}
    for ident in event["scene_ids"]:
        existing = decisions.get(("scene", ident))
        excluded = existing and existing["action"] in ("exclude", "revalidate")
        if verdict == "reject" and not excluded:
            add("scene", ident, "exclude", {"clip_rejection": True, "event": event["id"]})
        elif verdict == "approve" and excluded and ident not in rejected:
            if existing["action"] == "exclude" and json.loads(existing["payload"]).get("clip_rejection"):
                add("scene", ident, "clear", {"event": event["id"]})
    if repo.report(collection)[1] != quality_hash:
        raise ValueError("검수 중 품질 보고서가 변경됐습니다. 다시 검수하세요.")
    return {"revision": repo.revision(db), "verdict": verdict, "count": len(event["scene_ids"])}


def review_scope(repo, collection, purpose, reviewer, body, *, dry_run=False):
    with repo.session(write=not dry_run) as db:
        repo.assert_revision(db, body.get("revision"))
        report, quality_hash = repo.report(collection)
        if quality_hash != body.get("quality_hash"):
            raise ValueError("품질 보고서가 변경됐습니다. 새로고침 후 다시 검수하세요.")
        if body.get("action") in ("clip_approve", "clip_reject"):
            if dry_run:
                raise ValueError("클립 판정은 검수 화면에서 저장하세요.")
            return clip_decision(repo, db, collection, purpose, reviewer, body, report, quality_hash)
        kind, target, rows, bounds = scope_for(report, body)
        decisions = repo.actions(db, collection, purpose)
        queue = event_queue(report, decisions.values(), quality_hash)
        event_id = body.get("event")
        event = next((item for item in queue if item["id"] == event_id), None)
        if event_id and not event:
            raise ValueError("이벤트가 변경됐습니다. 새로고침 후 다시 검수하세요.")
        action = body.get("action")
        if action not in ("record", "exclude", "approve", "approve_pass", "prepare"):
            raise ValueError("검수 작업을 선택하세요.")
        if action == "prepare" and kind != "episode":
            raise ValueError("주행을 선택해 데이터셋 후보를 확인하세요.")
        approving = action in ("approve", "approve_pass", "prepare")
        if action == "record":
            if not event:
                raise ValueError("확인할 이벤트를 선택하세요.")
            rows = [row for row in rows if row["id"] in event["scene_ids"]]
            if not rows:
                raise ValueError("선택한 이벤트에 연결된 화면이 이 범위에 없습니다.")
        approved, blocked = approval_rows(repo, report, rows, queue, decisions, action, kind)
        affected = approved if approving else rows
        view_counts = Counter(row["view"] for row in affected)
        result = {
            "count": len(affected), "scope_count": len(rows), "views": dict(view_counts),
            "blocked": dict(blocked) if approving else {},
        }
        if dry_run:
            return result
        judgment = body.get("judgment")
        comment = body.get("comment", "")
        if not isinstance(judgment, str) or judgment not in JUDGMENTS or not isinstance(comment, str) or len(comment) > 1200:
            raise ValueError("검수 결과를 선택하세요.")
        if judgment == "other" and not comment.strip():
            raise ValueError("기타를 선택했으면 구체적인 설명을 입력하세요.")
        if approving and judgment not in ACCEPTED | {"other"}:
            raise ValueError("승인에 맞는 검수 결과를 선택하세요.")
        if not affected:
            pending = " · ".join(f"{key} {count}개" for key, count in blocked.items())
            raise ValueError(f"승인 가능한 화면이 없습니다. {pending}")
        if action == "approve" and len(approved) != len(rows):
            raise ValueError("선택 범위에 승인 불가 화면이 있습니다. 유효한 화면만 선택하세요.")
        if approving:
            repo.require_quality(report["episode_status"], JUDGMENTS[judgment])
            if report["policy_sha256"] != sha256(POLICY):
                raise ValueError("품질 정책이 변경됐습니다. 재검사 후 다시 검수하세요.")
            verify(confined(repo.root, "raw", collection), report["source_hash"])
        affected_ids = {row["id"] for row in affected}
        relevant = [
            item for item in queue if affected_ids.intersection(item["scene_ids"])
            and (not event or item["id"] == event["id"] or approving)
        ]
        evidence = [
            {key: item[key] for key in ("metric", "start_us", "end_us", "peak_us", "value", "threshold", "actors")}
            for item in relevant for item in item["findings"]
        ]
        summary = [
            f'{METRICS.get(item["metric"], (item["metric"],))[0]}'
            + (f' {item["peak_us"] / 1e6:.2f}초' if item["peak_us"] is not None else " (시각 기록 없음)")
            + (f' 측정 {item["value"]}, 기준 {item["threshold"]}' if isinstance(item["value"], (int, float)) else "")
            + (f' Actor {", ".join(map(str, item["actors"]))}' if item["actors"] else "")
            for item in evidence
        ]
        decision_label = "검수와 품질 조건을 충족한 데이터셋 포함 화면 준비" if action == "prepare" else JUDGMENTS[judgment]
        reason = " / ".join(part for part in (decision_label, comment.strip(), ", ".join(dict.fromkeys(summary))[:1600]) if part)
        payload = {**bounds, "judgment": judgment, "event": event_id, "evidence": evidence}

        def add(row_kind, row_target, row_action, data):
            db.execute("INSERT INTO audit VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (collection, row_target, row_kind, row_action, reason, reviewer,
                        purpose, quality_hash, dumps(data), now()))

        if action == "record":
            note_target = f"{event_id}/{kind}/{target}"
            add("event", note_target, "annotate", {**payload, "scene_ids": [row["id"] for row in affected]})
        elif action == "exclude":
            add(kind, target, "exclude", payload)
        else:
            if kind == "episode":
                # Separately attests the episode; evaluate() still requires each
                # scene's own approval at the current report hash.
                add("episode", target, "approve", payload)
            for row in approved:
                add("scene", row["id"], "approve", payload)
        if repo.report(collection)[1] != quality_hash:
            raise ValueError("검수 중 품질 보고서가 변경됐습니다. 다시 검수하세요.")
        return {**result, "revision": repo.revision(db)}
