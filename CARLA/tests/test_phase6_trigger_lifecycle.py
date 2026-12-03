"""CPU fixtures for the shared Level B seal and metrics lifecycle."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from test_phase6_export import TOOLS, build_fixture, export
from phase6_export_media import SIGNALS, check_signals  # noqa: E402
from phase6_trigger_metrics import warning_episodes  # noqa: E402
from phase6_evidence import RISK_POLICY, TriggerCandidates  # noqa: E402


ACTOR, START = 9, 1_000_000
EVENT = f"candidate:{ACTOR}:{START}"
CLOCKS = ("world_frame", "simulation_time_us", "route_time_us")


def row(phase, t, *, reason=None, actor=ACTOR, event=EVENT):
    source = {
        "kind": (
            "route_observation_ended"
            if reason == "route_ended_before_resolution"
            else "carla_active_scenario_snapshot"
        ),
        "world_frame": 100 + (t - START) // 50_000,
        "simulation_time_us": 3_000_000 + t,
        "route_time_us": t,
        "scenario_id": "scenario:1",
        "applicable": True,
        "gap_m": 3.0,
        "closing_mps": 2.0,
    }
    return {
        "level": "B",
        "phase": phase,
        "actor_id": actor,
        "event_id": event,
        "onset_route_time_us": START,
        "route_time_us": t,
        "ttc_s": 1.5,
        "source": source,
        **({"reason": reason} if reason is not None else {}),
    }


def contradictory_orders(candidate, detected, at):
    return (
        (
            "follows terminal",
            [candidate, at("ended", 2, "persistence_not_met"), detected],
        ),
        (
            "recovery precedes detection",
            [candidate, at("recovery_candidate", 4), detected],
        ),
        (
            "follows terminal",
            [
                candidate,
                detected,
                at("ended", 8, "evidence_gap_or_inapplicable"),
                at("recovery_candidate", 9),
            ],
        ),
        (
            "clocks must advance",
            [
                candidate,
                detected,
                at("recovery_candidate", 9),
                at("recovery_candidate", 7),
            ],
        ),
    )


class TriggerLifecycleTests(unittest.TestCase):
    def setUp(self):
        scratch = TOOLS.parents[1] / "CARLA/runs"
        scratch.mkdir(exist_ok=True)
        area = TemporaryDirectory(dir=scratch)
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.signal_path = self.root / SIGNALS
        self.signal_path.parent.mkdir()
        self.refs = SimpleNamespace(
            frame=lambda source: source["world_frame"], active_actor=lambda *args: True
        )

    def check_both(self, signals, modern=True):
        self.signal_path.write_text(
            "".join(json.dumps(item) + "\n" for item in signals)
        )
        detected, _ = check_signals(
            self.root, {SIGNALS}, self.refs, candidate_window=modern
        )
        warnings = warning_episodes(signals)
        self.assertEqual(
            set(detected),
            {item["event_id"] for item in warnings if item["state"] == "DETECTED"},
        )
        return warnings

    def test_each_contradiction_fails_the_canonical_export_and_metrics(self):
        run, attempt = build_fixture(
            self.root / "producer",
            mode="full",
            metric_inputs={
                "native_event": False,
                "official_messages": [],
                "ticks": 24,
                "risk_intervals": [(0, 16)],
            },
        )
        signal_path = attempt / SIGNALS
        original = signal_path.read_bytes()
        start, detection, _ = map(json.loads, original.splitlines())
        observations = [
            json.loads(line)
            for line in (attempt / "phase6/observations.jsonl")
            .read_bytes()
            .splitlines()
        ]

        def at(phase, step, reason=None):
            stamp = {key: observations[step][key] for key in CLOCKS}
            return {
                **detection,
                "phase": phase,
                "route_time_us": stamp["route_time_us"],
                "source": {**detection["source"], **stamp},
                **({"reason": reason} if reason else {}),
            }

        for message, signals in contradictory_orders(start, detection, at):
            with self.subTest(
                message=message, phases=[item["phase"] for item in signals]
            ):
                with self.assertRaisesRegex(ValueError, message):
                    warning_episodes(signals)
                try:
                    signal_path.write_text(
                        "".join(json.dumps(item) + "\n" for item in signals)
                    )
                    with self.assertRaisesRegex(ValueError, message):
                        export.export_attempt(
                            self.root, run, attempt, self.root / "export", fixture=True
                        )
                finally:
                    signal_path.write_bytes(original)

    def test_warning_lifecycle_checks_each_clock_and_does_not_exempt_legacy_windows(
        self,
    ):
        start, detection = row("candidate", START), row("detected", START + 300_000)
        recovery = row("recovery_candidate", START + 400_000)
        for at in CLOCKS:
            with self.subTest(axis=at):
                invalid = {
                    **recovery,
                    "source": {**recovery["source"], at: detection["source"][at]},
                }
                if at == "route_time_us":
                    invalid["route_time_us"] = invalid["source"][at]
                signals = [start, detection, invalid]
                with self.assertRaisesRegex(ValueError, "clocks must advance"):
                    warning_episodes(signals)
                with self.assertRaisesRegex(ValueError, "clocks must advance"):
                    self.check_both(signals, modern=False)

    def test_duplicate_detection_and_inconsistent_terminal_reasons_are_rejected(self):
        start, detection = row("candidate", START), row("detected", START + 300_000)
        tests = (
            (
                [start, detection, row("detected", START + 350_000)],
                "duplicate risk detection",
            ),
            (
                [
                    start,
                    detection,
                    row("ended", START + 350_000, reason="persistence_not_met"),
                ],
                "invalid terminal reason",
            ),
            (
                [
                    start,
                    detection,
                    row("ended", START + 900_000, reason="recovery_confirmed"),
                ],
                "invalid terminal reason",
            ),
            (
                [start, row("ended", START + 50_000, reason="actor_state_budget")],
                "invalid terminal reason",
            ),
            (
                [
                    start,
                    {
                        **row("ended", START, reason="route_ended_before_resolution"),
                        "source": start["source"],
                    },
                ],
                "invalid risk trigger source",
            ),
        )
        for signals, message in tests:
            with self.subTest(message=message, terminal=signals[-1].get("reason")):
                with self.assertRaisesRegex(ValueError, message):
                    warning_episodes(signals)
                with self.assertRaisesRegex(ValueError, message):
                    self.check_both(signals)

    def test_same_tick_budget_and_final_flush_and_partial_prefixes(self):
        start, detection = row("candidate", START), row("detected", START + 300_000)
        recovery = row("recovery_candidate", START + 400_000)
        cases = (
            ([start], "CANDIDATE_ONLY"),
            ([start, detection, recovery], "DETECTED"),
            (
                [start, row("ended", START, reason="actor_state_budget")],
                "CANDIDATE_ONLY",
            ),
            (
                [start, row("ended", START, reason="route_ended_before_resolution")],
                "CANDIDATE_ONLY",
            ),
            (
                [
                    start,
                    detection,
                    row(
                        "ended", START + 300_000, reason="route_ended_before_resolution"
                    ),
                ],
                "DETECTED",
            ),
            (
                [
                    start,
                    detection,
                    recovery,
                    row(
                        "ended", START + 400_000, reason="route_ended_before_resolution"
                    ),
                ],
                "DETECTED",
            ),
        )
        for signals, expected in cases:
            with self.subTest(
                phases=[item["phase"] for item in signals], expected=expected
            ):
                (item,) = self.check_both(signals)
                self.assertEqual(item["state"], expected)
        self.assertEqual(
            self.check_both([start, detection, recovery])[0]["end_reason"],
            "no_final_episode_state",
        )

    def test_actual_recovery_retries_reentry_and_actor_budget_output(self):
        signals = []

        def emit(signal):
            context = row(
                signal["phase"], signal["route_time_us"], reason=signal.get("reason")
            )
            source = context["source"]
            if "ttc_s" in signal:
                source["gap_m"] = signal["ttc_s"] * source["closing_mps"]
            signals.append({**signal, "source": source})

        trigger = TriggerCandidates(replace(RISK_POLICY, actor_limit=1), emit)
        for i in range(20):
            t = START + i * 100_000
            trigger.sample(
                ACTOR,
                t,
                gap_m=8.0 if i == 4 or 10 <= i <= 15 else 2.0,
                closing_mps=2.0,
                applicable=True,
            )
            if i == 0:
                trigger.sample(42, t, gap_m=2.0, closing_mps=2.0, applicable=True)
        trigger.flush(START + 1_900_000)
        summaries = self.check_both(signals)
        self.assertEqual(
            [item["state"] for item in summaries],
            ["DETECTED", "CANDIDATE_ONLY", "DETECTED"],
        )
        self.assertEqual(
            [item["end_reason"] for item in summaries],
            [
                "recovery_confirmed",
                "actor_state_budget",
                "route_ended_before_resolution",
            ],
        )
        self.assertEqual(
            sum(item["phase"] == "recovery_candidate" for item in signals), 2
        )
