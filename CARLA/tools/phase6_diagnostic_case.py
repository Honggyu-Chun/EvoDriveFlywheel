"""Optional ground truth with explicit synthetic provenance for CPU rule tests."""

from dataclasses import dataclass
import hashlib

from phase6_diagnostic_inputs import (
    OBSERVATIONS,
    known_clock,
    source_clock,
    strictly_before,
)
from phase6_export import project_source, read_json
from phase6_export_validation import IDENTITY, digest, integer, require


CASE_SCHEMA = "phase6-diagnostic-case/cpu-v1"
FACTS = {
    "plan_transform",
    "object_visibility_and_class",
    "actor_geometry",
    "right_of_way",
    "navigation_context",
}
COMPARISONS = (
    "OFFLINE_EXPERT_SAME_OBSERVATION",
    "SEPARATE_EXPERT_CLOSED_LOOP",
    "SIMILAR_SCENE_SAME_MAP",
    "LEARNER_FUTURE_ACTUAL",
)


@dataclass(frozen=True)
class SyntheticCase:
    path: str
    sha256: str
    input_sha256: str
    event_id: str
    facts: tuple
    comparisons: tuple

    @classmethod
    def open(cls, project, path, expected_sha, attempt, event_id):
        attempt.check_fixture_diagnosis()
        path = project_source(project, path)
        require(not path.is_relative_to(attempt.path), "case must be outside the seal")
        data, raw = read_json(path)
        sha = hashlib.sha256(raw).hexdigest()
        require(sha == digest(expected_sha), "CPU case SHA-256 mismatch")
        require(
            data.get("schema") == CASE_SCHEMA
            and data.get("source_kind") == "cpu_contract_fixture"
            and data.get("input_manifest_sha256") == attempt.sha256
            and data.get("identity") == attempt.identity
            and data.get("event_id") == event_id
            and isinstance(data.get("facts"), list)
            and len(data["facts"]) <= 32
            and isinstance(data.get("comparisons"), list)
            and len(data["comparisons"]) <= len(COMPARISONS),
            "CPU case provenance, identity or inventory mismatch",
        )
        require(
            all(
                isinstance(row, dict) and row.get("kind") in FACTS
                for row in data["facts"]
            )
            and all(
                isinstance(row, dict) and row.get("kind") in COMPARISONS
                for row in data["comparisons"]
            ),
            "unknown CPU fact or comparison kind",
        )
        require(
            len({row["kind"] for row in data["comparisons"]})
            == len(data["comparisons"]),
            "duplicate CPU comparison kind",
        )
        return cls(
            path.relative_to(project.resolve()).as_posix(),
            sha,
            attempt.sha256,
            event_id,
            tuple(data["facts"]),
            tuple(data["comparisons"]),
        )

    def source(self, row, group, index):
        return {
            "file": self.path,
            "file_scope": "project",
            "file_sha256": self.sha256,
            "json_pointer": f"/{group}/{index}",
            "source_kind": "cpu_contract_fixture",
            **source_clock(row),
            "actor_id": row.get("actor_id"),
            "observation_id": row.get("observation_id"),
            "prediction_id": row.get("prediction_id"),
        }

    def observations(self, kind, anchor, *, actor, time, observation, prediction):
        for index, row in enumerate(self.facts):
            if row["kind"] != kind:
                continue
            bound = (
                integer(actor)
                and integer(row.get("actor_id"))
                and row["actor_id"] == actor
                and known_clock(source_clock(row))
                and source_clock(row) == time
                and row.get("anchor") == anchor
                and isinstance(observation, str)
                and row.get("observation_id") == observation
                and row.get("prediction_id") == prediction
            )
            yield row, self.source(row, "facts", index), bound

    def comparison_refs(self, attempt, event, prediction):
        items = []
        plan, _ = read_json(attempt.path / "run.json")
        route = next(
            row
            for row in plan["routes"]
            if row["route"] == attempt.identity["route_id"]
        )
        for index, row in enumerate(self.comparisons):
            kind, time = row["kind"], source_clock(row)
            source = self.source(row, "comparisons", index)
            identity = row.get("identity")
            observation = row.get("observation_id")
            binding = (
                isinstance(identity, dict)
                and set(identity) == set(IDENTITY)
                and integer(identity.get("route_id"))
                and known_clock(time)
                and all(
                    isinstance(identity.get(field), str) and identity[field]
                    for field in IDENTITY[:-1]
                )
            )
            if binding and kind == "OFFLINE_EXPERT_SAME_OBSERVATION":
                binding = (
                    prediction is not None
                    and identity == attempt.identity
                    and time == prediction["clock"]
                    and row.get("observation_id") == prediction["observation_id"]
                )
            elif binding and kind == "LEARNER_FUTURE_ACTUAL":
                binding = (
                    event["occurred"] is not None
                    and identity == attempt.identity
                    and strictly_before(event["occurred"], time)
                    and any(
                        source_clock(obs) == time
                        and obs["observation_id"] == row.get("observation_id")
                        and isinstance(obs["observation_id"], str)
                        for obs in attempt.journal(OBSERVATIONS)
                    )
                )
            elif binding:
                binding = identity["attempt_id"] != attempt.identity["attempt_id"]
                if kind == "SIMILAR_SCENE_SAME_MAP":
                    binding = (
                        binding
                        and row.get("map_id") == route["town"]
                        and isinstance(row.get("similarity_basis"), str)
                        and bool(row["similarity_basis"].strip())
                    )
            learner_observation = None
            if binding and kind in (
                "OFFLINE_EXPERT_SAME_OBSERVATION",
                "LEARNER_FUTURE_ACTUAL",
            ):
                learner_observation = attempt.reference(
                    OBSERVATIONS,
                    time=time,
                    actor_id=event["row"].get("criterion_subject_id"),
                    observation_id=observation,
                )
            items.append(
                {
                    "kind": kind,
                    "status": "BOUND_CPU_REFERENCE" if binding else "UNVERIFIED",
                    "reason": None
                    if binding
                    else "comparison_identity_or_clock_unverified",
                    "reference_identity": identity,
                    "reference": source,
                    "bound_learner_observation": learner_observation,
                    "used_for_causal_rules": False,
                    "data_role": "evaluation_only",
                }
            )
        return items
