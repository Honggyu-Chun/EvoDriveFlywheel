"""Read the independently frozen first official Dev10 registration."""

from hashlib import sha256

from phase6_frozen_sim import DEV10_COMMIT, DEV10_PLAN_SHA, dev10_plan
from phase6_ingest import TRANSFER_ROOT, directory, json_object, read_file, require

REFERENCE = TRANSFER_ROOT / "reference/sim-w4-dev10-registered-export"
REGISTRATION_SHA = "20eccf455ca5bda19f966020ec37d9132352ad2c46759a9ef4441259b0ca7126"
BATCH_LOCK_SHA = "d27137ba214a5d5cf0c2a194887fa191fa98f81698ece914fc91ba4e0c65fe45"
OFFLINE_ADMISSION_SHA = "f8c336c8ff1fed19f3f200a4bccffa2788e09c2806f75ea416b76202b132c467"
OFFLINE_EXPORTER_SHA = "40803872effeb62da52f5d31ba3bf7592d76a6cf1be7624aa960bb5d311f75c2"
RECEIPT_FIELDS = ("evaluation_cohort", "run_sha256", "official_registration_sha256",
                  "sim_batch_lock_sha256", "sim_export_admission_patch_sha256")


def registered_dev10(seal):
    with directory(REFERENCE) as fd:
        registration = read_file(fd, "official-dev10-registration.json")
        batch = read_file(fd, "sim-batch-producer-lock.json")
    require(sha256(registration).hexdigest() == REGISTRATION_SHA and sha256(batch).hexdigest() == BATCH_LOCK_SHA,
            "official Dev10 registration or SIM batch lock SHA mismatch")
    registration, batch = json_object(registration), json_object(batch)
    run_sha = seal.files["run.json"]["sha256"]
    scope = seal.scope
    require(registration["schema"] == "phase6-official-dev10-registration/v1"
            and registration["source_kind"] == "approved_official_dev10_registration"
            and registration["evaluation_purpose"] == "official_dev10_initial_evaluation"
            and registration["data_role"] == batch["data_role"] == "evaluation_only"
            and registration["evaluation_batch_id"] == batch["evaluation_batch_id"] == scope["evaluation_batch_id"]
            and registration["input_run_sha256"] == batch["run_plan"]["sha256"] == run_sha,
            "capture is outside the registered official first Dev10 Batch Run")
    plan = dev10_plan()
    exporter = batch["offline_exporter_admission"]
    require(batch["schema"] == "phase6-sim-producer-lock/v2" and batch["source_kind"] == "carla_evaluation"
            and batch["producer_git_commit"] == DEV10_COMMIT and batch["registration"]["sha256"] == REGISTRATION_SHA
            and batch["execution_plan"]["sha256"] == DEV10_PLAN_SHA
            and registration["route_catalog_sha256"] == batch["route_catalog"]["sha256"] == plan["manifest_sha256"]
            and registration["official_dev10_xml_sha256"] == batch["official_dev10_xml"]["sha256"]
            and registration["route_ids"] == [entry["route"] for entry in batch["routes"]] == plan["route_ids"]
            and scope["route_id"] in registration["route_ids"]
            and exporter["patch"]["sha256"] == OFFLINE_ADMISSION_SHA and exporter["copy"]["sha256"] == OFFLINE_EXPORTER_SHA,
            "official Dev10 registration, Producer or export provenance disagrees")
    return {"evaluation_cohort": "dev10_first_capture", "run_sha256": run_sha,
            "official_registration_sha256": REGISTRATION_SHA, "sim_batch_lock_sha256": BATCH_LOCK_SHA,
            "sim_export_admission_patch_sha256": OFFLINE_ADMISSION_SHA}
