"""Opt-in fan-out from the existing v0.1 evaluator observer."""

import json
import os
from pathlib import Path
import sys
from time import perf_counter_ns

from phase6_level_c_observer import CandidateJournal, LevelCObserver, SCHEMA, encoded


class RuntimeObserver:
    def __init__(self, observer):
        self.observer = observer
        self.durations_ns = []
        self.calls = 0

    def guard(self, stage, action, *args):
        try:
            action(*args)
        except Exception as error:
            self.observer.journal.issues[f"runtime_{stage}_failed"] += 1
            print(f"Level C sidecar {stage}: {type(error).__name__}", file=sys.stderr)

    def emit(self, upstream):
        def writer(stream, row):
            upstream(stream, row)
            if stream == "official_events":
                self.guard("event", self.observer.official_event, row)

        return writer

    def after_tick(self, manager, snapshot, clock, game_time, blackboard):
        started = perf_counter_ns()

        def sample():
            self.observer.after_tick(
                manager,
                snapshot,
                clock,
                blackboard(),
                game_time_frame=game_time.get_frame(),
            )

        self.guard("sample", sample)
        self.calls += 1
        if len(self.durations_ns) < self.observer.journal.row_cap:
            self.durations_ns.append(perf_counter_ns() - started)

    def finish(self, complete):
        if not self.observer.journal.closed:
            self.guard("finalize", self.observer.finish, complete)
            self.guard("timing", self.write_timing)

    def write_timing(self):
        ordered = sorted(self.durations_ns)
        length = len(ordered)
        out = {
            **self.observer.journal.header,
            "measurement": "additional_post_tick_sidecar_wall_time_ns",
            "scope": "snapshot_reused_event_fanout_and_final_flush_excluded",
            "calls": self.calls,
            "timed_calls": length,
            "p50_ns": ordered[(length - 1) // 2] if length else None,
            "p95_ns": ordered[(length * 95 - 1) // 100] if length else None,
            "maximum_ns": ordered[-1] if length else None,
        }
        with (self.observer.journal.output / "capture-timing.json").open(
            "xb"
        ) as handle:
            handle.write(encoded(out))


def selected(context_path, identity, planned, *, source_kind="carla_evaluation"):
    output = os.environ.get("EVO_PHASE6_LEVEL_C_OUTPUT")
    if output is None:
        return None
    try:
        root = Path(os.environ["EVO_PHASE6_LEVEL_C_PROJECT_ROOT"])
        if os.environ.get("EVO_PHASE6_EXPOSURE_PREFLIGHT") == "1":
            from phase6_exposure_native import selected_exposure

            return selected_exposure(
                root, Path(output), context_path, identity, planned, source_kind
            )
        run = context_path.parents[3]
        expected = (
            run / "level-c-observations" / str(identity.route_id) / identity.attempt_id
        )
        plan = json.loads((run / "run.json").read_bytes())
        selection = plan.get("phase6_level_c_observer", {})
        role = selection.get("role")
        if (
            Path(output) != expected
            or context_path.resolve(strict=True) != context_path
            or not context_path.is_relative_to(root.resolve(strict=True))
            or plan["run_id"] != identity.evaluation_batch_id
            or selection.get("schema") != SCHEMA
            or role not in {"technical_validation_only", "dev10_first_capture"}
            or plan.get("set") != "dev10"
            or identity.route_id not in plan.get("route_ids", ())
        ):
            raise ValueError("Level C sidecar path or frozen Run selection differs")
        journal = CandidateJournal(root, expected, identity, source_kind)
        try:
            observer = LevelCObserver(
                journal,
                {row["name"]: row for row in planned.values()},
                full_dev10=role == "dev10_first_capture",
            )
        except Exception:
            journal.issues["runtime_install_failed"] += 1
            journal.finish(False)
            raise
        return RuntimeObserver(observer)
    except Exception as error:
        print(f"Level C sidecar install unavailable: {error}", file=sys.stderr)
        return None
