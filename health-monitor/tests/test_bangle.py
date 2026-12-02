import base64
import copy
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from healthdb.bangle import parse_bangle
from healthdb.bangle_transport import ExportAssembler, FrameDecoder, command, write_chunks
from healthdb.store import prepare


SESSION = "0123456789abcdef"  # Synthetic ephemeral watch session, never a radio ID.
NAME = "hmon-" + SESSION + ".log"


def record(seq=1, **changes):
    event = {"schema": "bangle-health-v1", "logger_version": "healthmon-1",
             "session_id": SESSION, "seq": seq, "type": "health",
             "device_time_ms": 1735689600000, "hardware": "BANGLEJS2", "firmware": "2v29",
             "battery_pct": 80, "charging": False,
             "payload": {"bpm": 71.5, "bpmConfidence": 88, "steps": 0, "movement": 123,
                         "activity": "UNKNOWN", "future_field": "retained"}}
    event.update(changes)
    return event


def wire(event):
    return b"HMON1 " + json.dumps({"kind": "event", "record": event}, separators=(",", ":")).encode() + b"\r\n"


def verified_clock(**changes):
    evidence = {"verified": True, "evidence_id": "synthetic-clock-check",
                "checked_at_utc": "2025-01-01T00:00:00Z", "watch_epoch_ms": 1735689600000,
                "first_seq": 1, "last_seq": 3, "max_skew_ms": 2000}
    evidence.update(changes)
    return {SESSION: evidence}


class BangleParserTests(unittest.TestCase):
    def test_original_events_quality_zero_steps_and_unknown_time_survive(self):
        source = wire(record())
        parsed = parse_bangle(source)
        self.assertEqual(parsed["issues"], [])
        pulse, steps, movement = parsed["observations"]
        self.assertEqual((pulse["metric"], pulse["value"], pulse["unit"]), ("Pulse", "71.5", "bpm"))
        self.assertEqual(steps["value"], "0")
        self.assertIsNone(pulse["measured_at"])
        self.assertIn("device_clock_unverified", pulse["flags"])
        self.assertIn("heart_rate_confidence_below_90", pulse["flags"])
        self.assertEqual(pulse["context"]["event"]["payload"]["future_field"], "retained")
        self.assertEqual(pulse["context"]["event"]["device_time_ms"], "1735689600000")
        self.assertEqual(movement["unit"], None)
        for observation in parsed["observations"]:
            prepare(observation)  # Existing store contract, without any I/O.
        self.assertEqual(parsed["provenance"]["acquisition_method"], "automatic_device")

    def test_only_scoped_clock_evidence_enables_utc_timestamp(self):
        parsed = parse_bangle(wire(record()), clock_evidence=verified_clock())
        self.assertEqual(parsed["observations"][0]["measured_at"], "2025-01-01T00:00:00.000+00:00")
        for changes in ({"verified": False}, {"first_seq": 2}, {"watch_epoch_ms": 1735689700000},
                        {"checked_at_utc": "2025-01-01T01:00:00+01:00"}, {"max_skew_ms": 60001},
                        {"evidence_id": ""}, {"first_seq": True}):
            parsed = parse_bangle(wire(record()), clock_evidence=verified_clock(**changes))
            self.assertIsNone(parsed["observations"][0]["measured_at"])

    def test_zero_missing_and_invalid_hr_never_become_zero_pulse(self):
        event = record(payload={"bpm": 0, "bpmConfidence": 0, "steps": 0})
        parsed = parse_bangle(wire(event))
        self.assertEqual([o["metric"] for o in parsed["observations"]], ["Steps"])
        self.assertEqual(parsed["issues"][0]["code"], "no_heart_rate_estimate")
        event["payload"] = {"bpm": "not numeric", "steps": -1, "movement": 0.5}
        self.assertEqual(parse_bangle(wire(event))["observations"], [])
        event["payload"] = {"steps": 4}
        self.assertEqual(len(parse_bangle(wire(event))["observations"]), 1)

    def test_stable_identity_deduplicates_retries_but_not_distinct_events(self):
        first = wire(record())
        parsed = parse_bangle(first + first + wire(record(seq=2)))
        self.assertEqual(len(parsed["observations"]), 6)
        self.assertEqual(parsed["metadata"]["duplicate_events"], 1)
        self.assertEqual(parsed["issues"], [])
        changed = record()
        changed["payload"]["bpm"] = 72
        parsed = parse_bangle(first + wire(changed))
        self.assertEqual(len(parsed["observations"]), 3)
        self.assertEqual(parsed["issues"][0]["code"], "conflicting_event_identity")

    def test_sequence_gaps_and_partial_uart_are_visible_without_fabrication(self):
        parsed = parse_bangle(wire(record()) + wire(record(seq=4)) + wire(record(seq=5))[:-2])
        self.assertEqual(len(parsed["observations"]), 6)
        self.assertEqual([i["code"] for i in parsed["issues"]], ["sequence_gap_or_reordering", "incomplete_uart_line"])
        self.assertEqual(parsed["provenance"]["review_state"], "needs_review")

    def test_wrong_model_schema_json_and_boolean_numbers_are_quarantined(self):
        sources = (wire(record(hardware="OTHER")), wire(record(schema="unknown")),
                   b'HMON1 {"kind":"event","kind":"event"}\n',
                   b'HMON1 {"kind":"event","record":NaN}\n')
        for source in sources:
            parsed = parse_bangle(source)
            self.assertTrue(parsed["issues"])
            self.assertFalse(parsed["observations"])
        event = record(payload={"bpm": True, "steps": False})
        self.assertFalse(parse_bangle(wire(event))["observations"])
        event = record(payload={"bpm": "71", "steps": "0"})
        self.assertFalse(parse_bangle(wire(event))["observations"])

    def test_no_input_mutation_or_personal_identifiers_added(self):
        evidence = verified_clock()
        original = copy.deepcopy(evidence)
        parsed = parse_bangle(wire(record()), clock_evidence=evidence)
        self.assertEqual(evidence, original)
        device = parsed["observations"][0]["device"]
        self.assertEqual(set(device), {"model", "firmware", "logger_version"})
        self.assertNotIn("address", json.dumps(device))


class BangleTransportTests(unittest.TestCase):
    def test_fragmented_uart_and_multiple_frames(self):
        payload = b">" + wire(record()) + b"prompt\n" + wire(record(seq=2))
        decoder = FrameDecoder()
        frames = []
        for fragment in write_chunks(payload, 7):
            frames.extend(decoder.feed(fragment))
        decoder.finish()
        self.assertEqual([frame["record"]["seq"] for frame in frames], ["1", "2"])

    def test_partial_or_oversized_frames_fail(self):
        decoder = FrameDecoder()
        decoder.feed(b"HMON1 {}")
        with self.assertRaises(ValueError):
            decoder.finish()
        with self.assertRaises(ValueError):
            FrameDecoder().feed(b"a" * 16385)

    def test_only_read_only_safe_commands_are_constructed(self):
        payload = command("read", "request_1", name=NAME, offset=20, length=64)
        self.assertTrue(payload.startswith(b"\x10global.HMON.read("))
        self.assertEqual(b"".join(write_chunks(payload)), payload)
        for action in ("erase", "setTime", "reset", "install"):
            with self.assertRaises(ValueError):
                command(action, "request_1")
        for options in ({"name": "../secret"}, {"name": NAME, "offset": True},
                        {"name": NAME, "length": 257}):
            with self.assertRaises(ValueError):
                command("read", "request_1", **options)
        with self.assertRaises(ValueError):
            command("info", "');reset();//")

    def test_export_requires_contiguous_exact_bytes_and_accepts_exact_retry(self):
        assembler = ExportAssembler(NAME, 6)
        def chunk(offset, data):
            return {"kind": "chunk", "name": NAME, "offset": str(offset),
                    "data_b64": base64.b64encode(data).decode()}
        assembler.add(chunk(0, b"abc"))
        assembler.add(chunk(0, b"abc"))
        self.assertEqual(assembler.next_offset, 3)
        with self.assertRaises(ValueError):
            assembler.add(chunk(0, b"abd"))
        with self.assertRaises(ValueError):
            assembler.add(chunk(4, b"ef"))
        with self.assertRaises(ValueError):
            assembler.finish()
        assembler.add(chunk(3, b"defGROWING"))
        self.assertEqual(assembler.finish(), b"abcdef")

    @unittest.skipUnless(shutil.which("node"), "Node is required for the simulated watch check")
    def test_watch_mock_verifies_live_only_default_and_optional_buffer_limit(self):
        root = Path(__file__).resolve().parents[1]
        completed = subprocess.run(["node", "--test", "devices/bangle2/test_logger.cjs"],
                                   cwd=root, capture_output=True, text=True, timeout=20)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


if __name__ == "__main__":
    unittest.main()
