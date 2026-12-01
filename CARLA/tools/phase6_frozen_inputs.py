"""Batch-local verified inputs for the Phase 6 launcher."""

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory


SNAPSHOT = ".frozen-inputs"
CHECKPOINT = Path("checkpoint")
ROUTE_XMLS = Path("routes")
WEIGHT = "model_0030.pth"
CONFIG = "config.yaml"


class InputDrift(ValueError):
    """A prepared snapshot changed across an evaluator boundary."""


def checked_digest(path, expected, target=None):
    """Hash exactly the bytes read or streamed into a new private file."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError(f"Input is not a regular file: {path}")
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
            if target is not None:
                target.write(block)
    if digest.hexdigest() != expected:
        raise ValueError(f"Frozen input SHA-256 mismatch: {path}")


class FrozenInputs:
    def __init__(self, run, plan):
        self.root = run / SNAPSHOT
        # Bench2Drive appends "+<run>" and the pinned agent splits on the first "+".
        if "+" in os.fspath(self.checkpoint):
            raise ValueError("Phase 6 frozen checkpoint path cannot contain '+'")
        self.digests = {
            CHECKPOINT / WEIGHT: plan["model"]["checkpoint_sha256"],
            CHECKPOINT / CONFIG: plan["model"]["config_sha256"],
            **{
                ROUTE_XMLS / f"{row['route']}.xml": row["xml_sha256"]
                for row in plan["routes"]
            },
        }
        self.anchor = None

    @property
    def available(self):
        return os.path.lexists(self.root)

    @property
    def checkpoint(self):
        return self.root / CHECKPOINT

    def route_xml(self, route):
        return self.root / ROUTE_XMLS / f"{route}.xml"

    def signature(self):
        # lstat rejects redirects. ctime covers chmod, replacement and write/restore;
        # access time is deliberately ignored because the child reads these files.
        directories = (Path("."), CHECKPOINT, ROUTE_XMLS)
        entries = []
        for name in (*directories, *self.digests):
            path = self.root / name
            info = path.lstat()
            directory = name in directories
            if (
                info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != (0o500 if directory else 0o400)
                or (
                    not stat.S_ISDIR(info.st_mode)
                    if directory
                    else not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                )
            ):
                raise ValueError(
                    f"Invalid frozen input owner, mode or file type: {path}"
                )
            entries.append(
                (
                    str(name),
                    info.st_dev,
                    info.st_ino,
                    info.st_mode,
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )
            )
        for name, expected in (
            (Path("."), {CHECKPOINT.name, ROUTE_XMLS.name}),
            (CHECKPOINT, {WEIGHT, CONFIG}),
            (
                ROUTE_XMLS,
                {name.name for name in self.digests if name.parent == ROUTE_XMLS},
            ),
        ):
            if {path.name for path in (self.root / name).iterdir()} != expected:
                raise ValueError(
                    f"Unexpected frozen input inventory: {self.root / name}"
                )
        return hashlib.sha256(
            json.dumps(entries, separators=(",", ":")).encode()
        ).hexdigest()

    def verify(self):
        self.anchor = self.signature()
        for name, expected in self.digests.items():
            checked_digest(self.root / name, expected)
        self.check()

    def check(self):
        try:
            current = self.signature()
        except (OSError, ValueError) as error:
            raise InputDrift(f"Frozen input continuity failed: {error}") from error
        if current != self.anchor:
            raise InputDrift(
                f"Frozen input changed during this invocation: {self.root}"
            )
        return current

    def prepare(self, sources):
        with TemporaryDirectory(dir=self.root.parent, prefix=".input-stage-") as tmp:
            staged = Path(tmp)
            for folder in (CHECKPOINT, ROUTE_XMLS):
                (staged / folder).mkdir(mode=0o700)
            for name, expected in self.digests.items():
                path = staged / name
                with path.open("xb") as target:
                    checked_digest(sources[name], expected, target)
                    target.flush()
                    os.fchmod(target.fileno(), 0o400)
                    os.fsync(target.fileno())
            for folder in (CHECKPOINT, ROUTE_XMLS, Path(".")):
                (staged / folder).chmod(0o500)
            # Runner holds both its port and Run locks when publishing the snapshot.
            if self.available:
                raise ValueError(f"Frozen input snapshot already exists: {self.root}")
            staged.rename(self.root)
        self.verify()


class BaselineLeadPath(os.PathLike):
    """Map the legacy launcher's route lookup while keeping its actual LEAD cwd."""

    def __init__(self, lead_root, route_xml):
        self.root = lead_root
        self.route_xml = route_xml
        self.route_lookup = (
            f"src/lead/routes/benchmark_routes/bench2drive/{route_xml.name}"
        )

    def __fspath__(self):
        return os.fspath(self.root)

    def __truediv__(self, relative):
        if relative != self.route_lookup:
            raise ValueError(f"Unexpected baseline route lookup: {relative}")
        return self.route_xml


def baseline_main(baseline):
    """Invoke the unmodified baseline CLI with the Phase 6 split route override."""
    lead_root = Path(sys.argv.pop(1))
    route_xml = Path(sys.argv.pop(1))
    baseline.LEAD = BaselineLeadPath(lead_root, route_xml)
    baseline.main()
