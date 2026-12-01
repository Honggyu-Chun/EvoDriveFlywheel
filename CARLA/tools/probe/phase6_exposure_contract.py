"""Frozen selection for the separate exposure preflight capture."""

from hashlib import sha256
from pathlib import Path


SCHEMA = "phase6-level-c-exposure/candidate-v1"
ROLE = "technical_exposure_preflight"
ROUTES = {
    25378: "YieldToEmergencyVehicle",
    17569: "SequentialLaneChange",
    2091: "NonSignalizedJunctionLeftTurn",
}
LEAD_REVISION = "3764f79698922896638638df8062f2e064034610"


def selection():
    directory = Path(__file__).resolve().parent
    names = (
        "phase6_exposure_contract.py",
        "phase6_exposure_native.py",
        "phase6_hooks.py",
        "phase6_level_c_observer.py",
        "phase6_level_c_runtime.py",
        "phase6_records.py",
    )
    return {
        "schema": SCHEMA,
        "role": ROLE,
        "lead_revision": LEAD_REVISION,
        "sources": {
            name: sha256((directory / name).read_bytes()).hexdigest() for name in names
        },
    }
