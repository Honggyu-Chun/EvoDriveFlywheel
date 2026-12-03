"""Audit a browser-only H.264 derivative against a sealed route overview."""

import argparse
from fractions import Fraction
from itertools import zip_longest
import json
from pathlib import Path

from phase6_export import fingerprint, project_source
from phase6_export_validation import require, rows


MEDIA_CAP = 48 * 1024**2
MAP_CAP = 16 * 1024**2


def audit(project, source, derivative, timeline):
    import av
    import numpy as np

    original, browser, mapping = (
        project_source(project, path) for path in (source, derivative, timeline)
    )
    require(original != browser, "the browser derivative must be a separate file")
    originals = fingerprint(original, MEDIA_CAP)
    browser_file = fingerprint(browser, MEDIA_CAP)
    index = fingerprint(mapping, MAP_CAP)
    verified = []
    first_browser = None
    with av.open(str(original)) as native, av.open(str(browser)) as derived:
        require(
            len(native.streams) == len(derived.streams) == 1,
            "unexpected browser asset streams",
        )
        a, b = native.streams.video[0], derived.streams.video[0]
        require(
            a.codec_context.name == "mjpeg"
            and b.codec_context.name == "h264"
            and (a.width, a.height) == (b.width, b.height) == (384, 256),
            "browser derivative geometry or codec differs",
        )
        for row, base, h264 in zip_longest(
            rows(mapping), native.decode(a), derived.decode(b)
        ):
            require(
                row is not None and base is not None and h264 is not None,
                "browser derivative frame count differs",
            )
            require(
                len(verified) < 1024
                and base.pts == row["pts"]
                and str(base.time_base) == row["pts_time_base"]
                and h264.pts is not None
                and h264.time_base is not None,
                "browser source index PTS differs",
            )
            native_time = Fraction(base.pts) * base.time_base
            browser_time = Fraction(h264.pts) * h264.time_base
            if first_browser is None:
                first_browser = browser_time
            require(
                abs(browser_time - first_browser - native_time) <= Fraction(1, 2000),
                "browser derivative closed a source gap or changed frame timing",
            )
            original_gray = base.to_ndarray(format="gray").astype("int16")
            derived_gray = h264.to_ndarray(format="gray").astype("int16")
            mean = float(np.abs(original_gray - derived_gray).mean())
            require(
                mean <= 6.0,
                "browser derivative pixels do not match corresponding frame",
            )
            verified.append(
                {
                    "world_frame": row["world_frame"],
                    "simulation_time_us": row["simulation_time_us"],
                    "original_pts": base.pts,
                    "original_time_base": str(base.time_base),
                    "browser_pts": h264.pts,
                    "browser_time_base": str(h264.time_base),
                    "gray_mean_absolute_error": mean,
                }
            )
    require(verified, "no verified browser derivative frames")
    return {
        "schema": "phase6/browser-derivative-audit-v1",
        "derivative_only": True,
        "original": originals,
        "route_pts": index,
        "browser": browser_file,
        "frames": verified,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project-root", "source", "derivative", "timeline"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = audit(args.project_root, args.source, args.derivative, args.timeline)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
