"""Timestamp and verify original JPEG packets in a bounded Matroska file."""

import hashlib
from fractions import Fraction


class VideoByteCap(OSError):
    pass


class BoundedFile:
    def __init__(self, stream, limit):
        self.stream, self.limit = stream, limit

    def write(self, data):
        if self.stream.tell() + len(data) > self.limit:
            raise VideoByteCap("Matroska byte limit exceeded")
        return self.stream.write(data)

    def __getattr__(self, name):
        return getattr(self.stream, name)


def pts_for(frame, first_us, time_base):
    return round(
        Fraction(frame["simulation_time_us"] - first_us, 1_000_000) / time_base
    )


def verify_video(path, frames):
    import av

    first_us = frames[0]["simulation_time_us"]
    with av.open(str(path), "r") as source:
        stream = source.streams.video[0]
        packets = (packet for packet in source.demux(stream) if packet.size)
        mapping = []
        for frame, packet in zip(frames, packets, strict=True):
            time_base = packet.time_base
            if (
                time_base is None
                or packet.pts != pts_for(frame, first_us, time_base)
                or packet.dts != packet.pts
                or hashlib.sha256(bytes(packet)).hexdigest() != frame["sha256"]
                or (mapping and packet.pts <= mapping[-1]["pts"])
            ):
                raise ValueError(
                    "Encoded PTS or packet identity differs from its source"
                )
            mapping.append(
                {"pts": packet.pts, "pts_time_base": str(time_base), **frame}
            )
        return mapping


def mux_frames(path, root, frames, *, nominal_hz, byte_limit, dimensions=(384, 384)):
    import av

    if not frames or any(
        b[key] <= a[key]
        for a, b in zip(frames, frames[1:])
        for key in ("world_frame", "simulation_time_us", "route_time_us")
    ):
        raise ValueError("Invalid or misordered source frames for Matroska")
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    pending = path.with_suffix(".partial")
    first_us = frames[0]["simulation_time_us"]
    with pending.open("x+b") as stream:
        try:
            with av.open(
                BoundedFile(stream, byte_limit), "w", format="matroska"
            ) as mux:
                video = mux.add_stream("mjpeg", rate=nominal_hz)
                video.width, video.height = dimensions
                video.pix_fmt = "yuvj420p"
                video.codec_context.thread_count = 1
                mux.start_encoding()
                for frame in frames:
                    raw = (root / frame["path"]).read_bytes()
                    if len(raw) != frame["bytes"]:
                        raise ValueError("Incorrect JPEG byte size")
                    packet = av.Packet(raw)
                    packet.stream = video
                    packet.time_base = video.time_base
                    packet.pts = packet.dts = pts_for(frame, first_us, video.time_base)
                    packet.duration = round(Fraction(1, nominal_hz) / video.time_base)
                    packet.is_keyframe = True
                    mux.mux(packet)
            stream.flush()
            mapping = verify_video(pending, frames)
            stream.seek(0)
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            output = {
                "bytes": pending.stat().st_size,
                "sha256": digest.hexdigest(),
                "path": path.name,
                "codec": "mjpeg",
                "container": "matroska",
                "nominal_hz": nominal_hz,
                "simulation_origin_us": first_us,
                "time_base": mapping[0]["pts_time_base"],
                "frames": len(mapping),
                "verified_packet_payload": "same SHA-256 as captured JPEG",
            }
            if dimensions != (384, 384):
                output.update(width=dimensions[0], height=dimensions[1])
            pending.replace(path)
        except Exception:
            pending.unlink(missing_ok=True)
            raise
    return output, mapping
