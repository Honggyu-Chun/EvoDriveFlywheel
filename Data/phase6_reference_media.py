"""Project only verified whole-drive presentation frames into blind reference review."""

from bisect import bisect_left
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile

import av

from phase6_capture_browser import playback
from phase6_capture_index import ROUTE_VIDEO, TIERS, compact, readable_index
from phase6_ingest import INCOMING, directory, require
from phase6_live import source_file, verified_artifact
from phase6_sim_export_check import rows

# The two archived first Attempts with unfinalized native mosaics have independently checked overview copies.
PRESERVED = {
    "16e59e2baa5202b7a676d2cdabb0644d387d9da41106831d336155e8e32d75ba":
        (17569, 26542080, "1bc4cd79ba3cdc2ddce08476f5ae23db41bb59614548091eae90dde8ff5055e7"),
    "af5e9097b6b5a7855ed475871a50faaf61afcdc566337c9054bf6f504a13bb2e":
        (25378, 35880960, "c38c21534b09de3c5d743dbc335dc235de739b3f9814d0ccae5d42f628227b74"),
}
MAX_FRAMES = 4096
CADENCE_US = 250_000
MKV_ROUNDING_US = 500
CLOCKS = ("world_frame", "simulation_time_us", "route_time_us")


@dataclass(frozen=True)
class ReferenceMedia:
    source: Path | bytes | None
    sha256: str
    state: str
    frames: list
    coverage: list

    def anchor(self, pts_us):
        require(type(pts_us) is int and 0 <= pts_us <= 2**53 - 1, "실제 영상 PTS를 선택하세요.")
        index = bisect_left(self.frames, pts_us, key=lambda row: row["pts_us"])
        require(index < len(self.frames) and self.frames[index]["pts_us"] == pts_us,
                "봉인 영상에 없는 PTS입니다.")
        return self.frames[index]


def frame(row, pts, visibility, observation):
    timestamp = pts * 1_000_000
    require(timestamp.denominator == 1 and all(type(row[key]) is int for key in CLOCKS)
            and isinstance(observation, str) and isinstance(visibility, list)
            and all(value in {f"rgb_{i}" for i in range(1, 7)} for value in visibility),
            "검수 영상의 관측 프레임을 확인할 수 없습니다.")
    return {**{key: row[key] for key in CLOCKS}, "pts_us": int(timestamp), "observation_id": observation,
            "missing_cameras": sorted(set(visibility))}


def reference_media(source, digest, state, frames):
    require(0 < len(frames) <= MAX_FRAMES and frames[0]["pts_us"] == 0, "지원하는 영상 프레임 범위를 벗어났습니다.")
    segments = []
    prior = None
    origin = frames[0]["simulation_time_us"]
    for row in frames:
        require(abs(row["simulation_time_us"] - origin - row["pts_us"]) <= MKV_ROUNDING_US,
                "영상 시간과 원본 시뮬레이션 시간이 다릅니다.")
        delta_pts = row["pts_us"] - prior["pts_us"] if prior else 0
        if prior:
            require(row["world_frame"] > prior["world_frame"] and row["route_time_us"] >= prior["route_time_us"]
                    and row["simulation_time_us"] > prior["simulation_time_us"] and delta_pts > 0, "영상과 관측 순서가 다릅니다.")
        visible = len(row["missing_cameras"]) < 6
        if visible:
            if not segments or delta_pts > CADENCE_US or len(prior["missing_cameras"]) == 6:
                segments.append({"start": row, "end": row})
            else:
                segments[-1]["end"] = row
        prior = row
    if state == "complete" and (len(segments) != 1 or any(row["missing_cameras"] for row in frames)):
        state = "partial"
    return ReferenceMedia(source, digest, state, frames, segments)


@lru_cache(maxsize=2)
def preserved_archive(digest):
    route, size, expected = PRESERVED[digest]
    incoming = INCOMING / f"w4-dev10-derived-{route}"
    with directory(incoming) as fd, source_file(fd, f"incident-{route}-recorded-and-derived.tar") as (stream, info):
        require(info.st_size == size, "보존 영상 아카이브 크기가 다릅니다.")
        raw = stream.read(size + 1)
    require(len(raw) == size and sha256(raw).hexdigest() == expected, "보존 영상 아카이브 봉인이 다릅니다.")
    allowed = {"derived/overview.mp4", "derived/replay.json"}
    found = {}
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
        for member in archive:
            if member.name in allowed:
                require(member.isfile() and member.name not in found and 0 < member.size < 4 * 1024**2,
                        "보존 영상 파일 항목이 다릅니다.")
                found[member.name] = archive.extractfile(member).read(member.size + 1)
                require(len(found[member.name]) == member.size, "보존 영상 파일이 잘렸습니다.")
    replay = json.loads(found["derived/replay.json"])
    overview = replay["overview"]
    video = found["derived/overview.mp4"]
    digest_video = sha256(video).hexdigest()
    require(digest_video == overview["asset"]["sha256"] and len(video) == overview["asset"]["bytes"]
            and replay["schema"] == "phase6-preserved-tier-replay/v1" and replay["source_seal"]["manifest_sha256"] == digest
            and replay["source_kind"] == "carla_evaluation_derived_review" and replay["data_role"] == "evaluation_only"
            and replay["repeated_frames"] == replay["synthetic_frames"] == 0, "보존 영상 출처가 다릅니다.")
    with av.open(BytesIO(video)) as media:
        stream, = media.streams.video
        points = [frame.pts * frame.time_base for frame in media.decode(stream)]
        require(stream.codec_context.name == "h264" and points == [
            row["display_pts"] * Fraction(row["display_time_base"]) for row in overview["frame_map"]
        ], "보존 영상의 실제 PTS가 다릅니다.")
    return video, digest_video, replay["identity"], overview["frame_map"]


def reference_overview(store, seal, receipt, folder):
    if ROUTE_VIDEO in seal.files:
        # Only this fixed role is allowed. No event media or event-derived metadata crosses this boundary.
        verified_artifact(folder, receipt, ROUTE_VIDEO)
        source, proof = playback(store, seal, receipt, "route_overview", ROUTE_VIDEO)
        with readable_index(store.index(folder, receipt)) as db:
            values = [json.loads(row[0]) for row in db.execute(
                "SELECT row FROM timeline WHERE video='route_overview' ORDER BY pts LIMIT ?", (MAX_FRAMES + 1,)
            )]
        require(len(values) == proof["verified_frames"]
                and sha256(compact(values).encode()).hexdigest() == proof["source_timeline_sha256"],
                "영상 PTS 목록이 검증 자료와 다릅니다.")
        return reference_media(source, proof["sha256"], receipt["video_tiers"]["route_video"]["state"], [
            frame(row, row["pts"] * Fraction(row["pts_time_base"]),
                  row["capture"]["missing_tiles"], row["capture"]["observation_id"]) for row in values
            if not row["capture"].get("synthetic_frame") and not row["capture"].get("repeated_frame")
        ])
    if seal.digest not in PRESERVED:
        return None
    video, digest, scope, mapping = preserved_archive(seal.digest)
    require(scope == seal.scope and receipt["video_tiers"]["route_video"]["reason"] == "tier_status_unfinalized",
            "보존 영상의 원본 봉인이 다릅니다.")
    source_index = verified_artifact(folder, receipt, TIERS + "route-frames.jsonl")
    original = {row["world_frame"]: row for row in rows(source_index)}
    require(len(mapping) == len(original), "보존 영상의 원본 가시 범위가 다릅니다.")
    projected = []
    for row in mapping:
        source = original[row["world_frame"]]
        capture = source["capture"]
        require(all(row[key] == source[key] for key in CLOCKS) and row["source_jpeg_sha256"] == source["sha256"]
                and row["observation_id"] == capture["observation_id"] and row["missing_tiles"] == capture["missing_tiles"]
                and not capture["synthetic_frame"] and not capture["repeated_frame"],
                "보존 영상의 실제 관측 참조가 다릅니다.")
        jpeg = TIERS + "route-jpeg/" + source["path"]
        require(seal.files[jpeg]["sha256"] == source["sha256"], "보존 영상의 원본 JPEG 봉인이 다릅니다.")
        projected.append(frame(row, row["display_pts"] * Fraction(row["display_time_base"]),
                               row["missing_tiles"], row["observation_id"]))
    return reference_media(video, digest, "preserved_partial", projected)
