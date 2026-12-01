"""Create an optional H.264 playback copy with the original presentation map."""

import argparse
import fcntl
from fractions import Fraction
from hashlib import sha256
from itertools import zip_longest
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

import av
import numpy as np

from phase6_capture_index import compact, read_timeline, readable_index
from phase6_ingest import directory, identifier, json_object, read_file, require, sync_directory
from phase6_live import PILOT_BUDGET, READ_CHUNK, file_identity, verified_artifact, write_json
from phase6_native_capture import NativeCaptureStore

PLAYBACK = "playback.mp4"
PROOF = "playback.json"
VIDEO_MAX = 256 * 1024**2


def target_folder(store, receipt, video):
    return store.root / "browser" / receipt["evaluation_run_id"] / receipt["attempt_id"] / receipt["manifest_sha256"] / identifier(video)


def content_sha(path):
    digest = sha256()
    with path.open("rb") as stream:
        while part := stream.read(READ_CHUNK):
            digest.update(part)
    return digest.hexdigest()


def playback(store, seal, receipt, video, source_artifact=None):
    folder = target_folder(store, receipt, video)
    with directory(folder) as fd:
        details = json_object(read_file(fd, PROOF))
    artifact = details["source_artifact"]
    require((source_artifact is None or artifact == source_artifact) and artifact in seal.files
            and details["source_sha256"] == seal.files[artifact]["sha256"]
            and details["manifest_sha256"] == seal.digest and details["video_id"] == video
            and details["source_kind"] == receipt["source_kind"], "browser derivative source identity differs")
    path = folder / PLAYBACK
    require(file_identity(path) == details["file_identity"], "browser derivative file changed")
    return path, {key: value for key, value in details.items() if key != "file_identity"}


def transcode(source, target, rows, rate, base):
    with av.open(str(source)) as original, av.open(str(target), "w", format="mp4", options={"movflags": "faststart"}) as output:
        decoder = original.streams.video[0]
        decoder.codec_context.thread_count = 1
        stream = output.add_stream("libx264", rate=rate, options={"preset": "fast", "tune": "zerolatency", "crf": "20"})
        stream.width, stream.height = decoder.width, decoder.height
        require(stream.width % 2 == 0 and stream.height % 2 == 0, "browser YUV420 requires even source dimensions")
        stream.pix_fmt = "yuv420p"
        stream.time_base = stream.codec_context.time_base = base
        stream.codec_context.thread_count = 1
        for frame, row in zip_longest(original.decode(video=0), rows):
            require(frame is not None and row is not None and frame.pts * frame.time_base == row["pts"] * Fraction(row["pts_time_base"]),
                    "original presentation frame differs from verified PTS map")
            rgb = frame.reformat(format="yuv420p")
            rgb.pts, rgb.time_base = row["pts"], base
            for packet in stream.encode(rgb):
                output.mux(packet)
            require(target.stat().st_size <= VIDEO_MAX, "browser derivative video exceeds the per-file budget")
        for packet in stream.encode():
            output.mux(packet)
    maximum_error = 0.0
    with av.open(str(source)) as original, av.open(str(target)) as check:
        require(check.streams.video[0].codec_context.name == "h264", "browser derivative codec is not H.264")
        original.streams.video[0].codec_context.thread_count = 1
        check.streams.video[0].codec_context.thread_count = 1
        for before, frame, row in zip_longest(original.decode(video=0), check.decode(video=0), rows):
            require(before is not None and frame is not None and row is not None
                    and frame.pts * frame.time_base == row["pts"] * Fraction(row["pts_time_base"]),
                    "browser derivative differs from original PTS or Frame count")
            original_gray = before.to_ndarray(format="gray").astype("int16")
            playback_gray = frame.to_ndarray(format="gray").astype("int16")
            require(original_gray.shape == playback_gray.shape, "browser derivative dimensions differ")
            difference = float(np.abs(original_gray - playback_gray).mean())
            require(difference <= 6.0, "browser derivative differs from the corresponding original picture")
            maximum_error = max(difference, maximum_error)
    return maximum_error


def derive_browser_video(store, run, attempt, expected, video):
    seal, receipt, bundle = store.read(run, attempt, expected)
    with readable_index(store.index(bundle, receipt)) as db:
        video_row = read_timeline(db, video, limit=1)
        require(video_row is not None and 0 < video_row["total"] <= 4096, "no validated native media to derive")
        rows = [json.loads(row) for row, in db.execute("SELECT row FROM timeline WHERE video=? ORDER BY pts", (video,))]
    artifact = video_row["artifact"]
    source = verified_artifact(bundle, receipt, artifact)
    media = video_row["metadata"]["video"]
    base = Fraction(media["time_base"])
    require(base > 0 and rows[0]["pts"] == 0 and all(Fraction(row["pts_time_base"]) == base for row in rows),
            "browser derivative needs the verified zero-origin PTS mapping")
    target = target_folder(store, receipt, video)
    with directory(store.root) as fd:
        lock = os.open(".browser.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
        with os.fdopen(lock, "r+b") as ref:
            require(stat.S_ISREG(os.fstat(ref.fileno()).st_mode), "invalid browser derivation lock")
            fcntl.flock(ref, fcntl.LOCK_EX)
            if target.exists() or target.is_symlink():
                return playback(store, seal, receipt, video, artifact)[1], False
            return publish_browser_copy(store, seal, receipt, target, video, source, artifact, media, base, rows), True


def publish_browser_copy(store, seal, receipt, target, video, source, artifact, media, base, rows):
    parent = store.root
    for segment in target.relative_to(store.root).parts[:-1]:
        parent /= segment
        parent.mkdir(mode=0o700, exist_ok=True)
        with directory(parent):
            pass
    used = 0
    for path in (store.root / "browser").rglob(PLAYBACK):
        info = path.stat(follow_symlinks=False)
        require(stat.S_ISREG(info.st_mode), "unsupported browser derivative path")
        used += info.st_size
    with TemporaryDirectory(dir=store.root, prefix=".browser-") as scratch:
        entry = Path(scratch) / "entry"
        entry.mkdir(mode=0o700)
        output = entry / PLAYBACK
        maximum_error = transcode(source, output, rows, media["nominal_hz"], base)
        size = output.stat().st_size
        require(size <= VIDEO_MAX and used + size <= PILOT_BUDGET, "browser derivative byte budget exceeded")
        with output.open("rb") as stream:
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
        details = {
            "video_id": video, "manifest_sha256": seal.digest, "source_kind": receipt["source_kind"],
            "evaluation_run_id": receipt["evaluation_run_id"], "attempt_id": receipt["attempt_id"],
            "source_artifact": artifact, "source_sha256": seal.files[artifact]["sha256"],
            "sha256": content_sha(output), "bytes": size, "codec": "h264", "container": "mp4",
            "verified_frames": len(rows), "source_timeline_sha256": sha256(compact(rows).encode()).hexdigest(),
            "first_source_pts": rows[0]["pts"], "last_source_pts": rows[-1]["pts"], "source_pts_time_base": str(base),
            "gray_max_frame_mean_absolute_error": maximum_error,
            "file_identity": file_identity(output),
        }
        write_json(entry / PROOF, (json.dumps(details, indent=2) + "\n").encode())
        sync_directory(entry)
        entry.rename(target)
        for folder in target.parents:
            sync_directory(folder)
            if folder == store.root:
                break
    return {key: value for key, value in details.items() if key != "file_identity"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("store", type=Path)
    parser.add_argument("run")
    parser.add_argument("attempt")
    parser.add_argument("expected_sha256")
    parser.add_argument("video")
    args = parser.parse_args()
    details, created = derive_browser_video(NativeCaptureStore(args.store), args.run, args.attempt, args.expected_sha256, args.video)
    print(json.dumps({**details, "created": created}, indent=2))


if __name__ == "__main__":
    main()
