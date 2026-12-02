"""Synthetic wire bytes only; no UART hardware or real radar records."""

from contextlib import ExitStack, redirect_stderr
import io
import json
from pathlib import Path
import runpy
import selectors
import stat
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from healthdb import radar_mr60bha2 as radar
from healthdb.storage import StorageError


def wire_frame(message_type, payload, frame_id=0):
    # Independent byte fixture encoder; receiver never transmits this frame.
    header = b"\x01" + struct.pack(">HHH", frame_id, len(payload), message_type)
    header_xor = payload_xor = 0
    for byte in header:
        header_xor ^= byte
    for byte in payload:
        payload_xor ^= byte
    return header + bytes([header_xor ^ 0xFF]) + payload + bytes([payload_xor ^ 0xFF])


class RadarFrameTests(unittest.TestCase):
    def test_documented_float_byte_order_and_known_checksums(self):
        # Manual's little-endian float example is approximately 20.3.
        wire = bytes.fromhex("01 00 00 00 04 0a 14 e4 66 66 a2 41 1c")
        frame = radar.FrameParser().feed(wire)[0]
        self.assertEqual((frame.frame_id, frame.message_type, frame.raw), (0, 0x0A14, wire))
        decoded = radar.decode_frame(frame)
        self.assertAlmostEqual(decoded["values"]["rate_per_minute"], 20.3, places=5)
        self.assertIn("sensor_measurement_time_unknown", decoded["quality_flags"])

    def test_stream_splits_at_every_position_and_keeps_concatenated_frames(self):
        one = wire_frame(0x0A14, struct.pack("<f", 15.5), 0x1234)
        two = wire_frame(0x0A15, struct.pack("<f", 63.25), 0xABCD)
        for split in range(len(one) + 1):
            with self.subTest(split=split):
                parser = radar.FrameParser()
                frames = parser.feed(one[:split]) + parser.feed(one[split:] + two)
                self.assertEqual([frame.raw for frame in frames], [one, two])
                self.assertEqual([frame.start_offset for frame in frames], [0, len(one)])
                self.assertEqual([frame.frame_id for frame in frames], [0x1234, 0xABCD])
                self.assertEqual(parser.pending_bytes, 0)

    def test_noise_and_bad_header_or_data_checksum_resynchronize(self):
        good = wire_frame(0x0A14, struct.pack("<f", 14.5))
        bad_header = bytearray(good)
        bad_header[7] ^= 0x40
        bad_data = bytearray(good)
        bad_data[-1] ^= 0x20
        stream = b"noise" + bad_header + bad_data + good
        parser = radar.FrameParser()
        self.assertEqual([frame.raw for frame in parser.feed(stream)], [good])
        self.assertGreaterEqual(parser.header_errors, 1)
        self.assertGreaterEqual(parser.data_errors, 1)
        self.assertEqual(parser.discarded_bytes, len(stream) - len(good))

    def test_excessive_payload_length_cannot_block_later_frame(self):
        header = b"\x01" + struct.pack(">HHH", 0, 60000, 0x0A14)
        stream = header + bytes([radar.checksum(header)]) + wire_frame(0x0A15, struct.pack("<f", 60))
        parser = radar.FrameParser()
        frames = parser.feed(stream)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].message_type, 0x0A15)
        self.assertEqual(parser.length_errors, 1)

    def test_partial_frame_is_reported_without_fabricating_value(self):
        parser = radar.FrameParser()
        partial = wire_frame(0x0A15, struct.pack("<f", 60))[:-1]
        self.assertEqual(parser.feed(partial), [])
        self.assertEqual(parser.stats()["pending_bytes"], len(partial))

    def test_phases_require_twelve_payload_bytes_despite_manual_length_typo(self):
        parser = radar.FrameParser()
        valid = parser.feed(wire_frame(0x0A13, struct.pack("<fff", 1, 2, 3)))[0]
        invalid = parser.feed(wire_frame(0x0A13, struct.pack("<f", 1)))[0]
        self.assertEqual(radar.decode_frame(valid)["values"], {"total_phase": 1, "breath_phase": 2, "heart_phase": 3})
        self.assertEqual(radar.decode_frame(invalid)["status"], "unexpected_payload_length")

    def test_nonfinite_and_zero_rates_remain_visible_without_becoming_normal(self):
        for value in (0, -1, float("nan"), float("inf")):
            with self.subTest(value=value):
                frame = radar.FrameParser().feed(wire_frame(0x0A15, struct.pack("<f", value)))[0]
                decoded = radar.decode_frame(frame)
                self.assertIn("rate_unavailable_or_invalid", decoded["quality_flags"])
                self.assertIn("not_clinically_validated", decoded["quality_flags"])
                json.dumps(decoded, allow_nan=False)

    def test_distance_flag_controls_availability_without_discarding_wire_float(self):
        for flag in (0, 1, 7):
            with self.subTest(flag=flag):
                frame = radar.FrameParser().feed(wire_frame(0x0A16, struct.pack("<If", flag, 80)))[0]
                values = radar.decode_frame(frame)["values"]
                self.assertEqual(values["wire_distance_cm"], 80)
                self.assertEqual(values["distance_cm"], 80 if flag == 1 else None)

    def test_unknown_types_preserved_and_reported_firmware_not_inferred(self):
        unknown_wire = wire_frame(0x1234, b"synthetic payload")
        unknown = radar.FrameParser().feed(unknown_wire)[0]
        self.assertEqual(radar.decode_frame(unknown)["status"], "preserved_only")
        self.assertEqual(unknown.raw, unknown_wire)
        firmware = radar.FrameParser().feed(wire_frame(0xFFFF, bytes([7, 1, 6, 12])))[0]
        self.assertEqual(radar.decode_frame(firmware)["values"], {"project": 7, "major": 1, "minor": 6, "modified": 12})


class RadarCaptureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="synthetic-radar-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for name, replacement in (("data_root", lambda: self.root), ("require_nas_path", lambda path: Path(path))):
            guard = mock.patch.object(radar, name, side_effect=replacement)
            guard.start()
            self.addCleanup(guard.stop)

    def log(self, session="synthetic-session"):
        log = radar.CaptureLog(session, firmware_label="unknown", transport="direct-uart-tinyframe")
        self.addCleanup(log.close)
        return log

    def test_exact_chunks_arrival_clocks_quality_and_noise_are_preserved(self):
        log = self.log()
        parser = radar.FrameParser()
        wire = wire_frame(0x0A15, struct.pack("<f", 64))
        chunks = [b"noise" + wire[:5], wire[5:]]
        for index, chunk in enumerate(chunks):
            log.receive(parser, chunk, received_at=f"2026-12-02T00:00:0{index}+00:00", monotonic_ns=100 + index)
        entries = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(entries[0]["source_kind"], "contactless_radar_estimate")
        self.assertEqual(entries[0]["database_import"], "disabled")
        rx = [entry for entry in entries if entry["kind"] == "rx"]
        self.assertEqual([bytes.fromhex(entry["raw_hex"]) for entry in rx], chunks)
        frame = entries[-1]
        self.assertEqual(frame["raw_hex"], wire.hex())
        self.assertEqual(frame["completing_rx_sequence"], 2)
        self.assertEqual(frame["monotonic_ns"], 101)
        self.assertEqual(frame["stream_offset"], 5)
        self.assertEqual(entries[0]["clock_sync"], "unverified")

    def test_raw_bytes_are_flushed_before_parser_sees_them(self):
        log = self.log()
        parser = mock.Mock()

        def inspect(chunk):
            events = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(bytes.fromhex(events[-1]["raw_hex"]), chunk)
            return []

        parser.feed.side_effect = inspect
        with mock.patch.object(radar.os, "fsync") as sync:
            log.receive(parser, b"synthetic", received_at="2026-12-02T00:00:00+00:00", monotonic_ns=1)
        sync.assert_called_once()

    def test_nas_failure_stops_capture_before_parser_or_local_fallback(self):
        with mock.patch.object(radar, "data_root", side_effect=StorageError("synthetic offline")):
            with self.assertRaises(StorageError):
                self.log()
        self.assertEqual(list(self.root.iterdir()), [])
        log = self.log()
        parser = mock.Mock()
        before = log.path.read_bytes()
        with mock.patch.object(radar, "require_nas_path", side_effect=StorageError("synthetic offline")):
            with self.assertRaises(StorageError):
                log.receive(parser, b"synthetic", received_at="2026-12-02T00:00:00+00:00", monotonic_ns=1)
        parser.feed.assert_not_called()
        self.assertEqual(log.path.read_bytes(), before)

    def test_refuses_session_reuse_parent_traversal_and_unverified_transport(self):
        self.log()
        with self.assertRaises(FileExistsError):
            self.log()
        with self.assertRaises(ValueError):
            self.log("../escape")
        with self.assertRaises(ValueError):
            radar.CaptureLog("synthetic", firmware_label="unknown", transport="esphome-usb-assumed-raw")

    def test_default_preflight_creates_unconfirmed_nas_profile_without_uart_io(self):
        with mock.patch.object(radar.os, "open") as open_uart:
            result = radar.preflight_profile()
        open_uart.assert_not_called()
        self.assertFalse(result["capture_ready"])
        self.assertFalse(result["uart_opened"])
        path = self.root / "devices" / "mr60bha2" / "profile.json"
        profile = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsNone(profile["serial_by_id"])
        self.assertFalse(profile["model_confirmed"])
        before = path.read_bytes()
        radar.preflight_profile()
        self.assertEqual(path.read_bytes(), before)

    def ready_profile(self):
        return radar.profile_template() | {
            "model_confirmed": True, "transport_confirmed": True,
            "supply_confirmed": True, "supply": "kit_5v_at_least_1a",
            "rx_gnd_only_confirmed": True, "uart_logic_volts": 3.3,
            "serial_by_id": "/dev/serial/by-id/SYNTHETIC_TEST_RECEIVER",
        }

    def test_profile_capture_reads_identifiers_on_nas_and_summary_omits_them(self):
        path = self.root / "synthetic-profile.json"
        profile = self.ready_profile()
        path.write_text(json.dumps(profile), encoding="utf-8")
        summary = {"status": "capture_saved_on_nas", "chunks": 1, "frames": 1}
        with mock.patch.object(radar, "capture_uart", return_value=summary) as capture:
            result = radar.capture_from_profile(path)
        self.assertEqual(capture.call_args.args, (Path(profile["serial_by_id"]),))
        self.assertEqual(capture.call_args.kwargs["hardware_profile"], profile)
        self.assertEqual(capture.call_args.kwargs["firmware_label"], "unknown")
        self.assertRegex(capture.call_args.kwargs["session_id"], r"^capture-\d{8}T\d{6}-[0-9a-f]{12}$")
        self.assertNotIn("SYNTHETIC_TEST_RECEIVER", json.dumps(result))

    def test_unconfirmed_or_invalid_profile_never_opens_uart(self):
        for changes in ({"supply_confirmed": False}, {"rx_gnd_only_confirmed": False},
                        {"uart_logic_volts": 5}, {"serial_by_id": "/tmp/synthetic"},
                        {"capture_seconds": float("inf")}):
            with self.subTest(changes=changes):
                path = self.root / "synthetic-profile.json"
                path.write_text(json.dumps(self.ready_profile() | changes), encoding="utf-8")
                with mock.patch.object(radar, "capture_uart") as capture:
                    with self.assertRaises(ValueError):
                        radar.capture_from_profile(path)
                capture.assert_not_called()


class SyntheticTermiosError(Exception):
    """Like termios.error, deliberately not derived from OSError."""


class RadarTTYFailureTests(unittest.TestCase):
    def tty(self, *, ioctl_error=None, setup_error=None, read_error=None, restore_error=None,
            close_error=None, end_error=None, log_close_error=None):
        context = ExitStack()
        self.addCleanup(context.close)
        self.events = []
        self.log = mock.Mock()
        if end_error:
            self.log.write.side_effect = end_error
        else:
            self.log.write.side_effect = self.events.append
        self.log.close.side_effect = log_close_error
        self.termios = SimpleNamespace(
            TIOCEXCL=0x540C, CS8=0x30, CREAD=0x80, CLOCAL=0x800,
            B115200=115200, VMIN=6, VTIME=5, TCSANOW=0,
            tcgetattr=mock.Mock(side_effect=lambda descriptor: [0, 0, 0, 0, 0, 0, [0] * 32]),
            tcsetattr=mock.Mock(side_effect=[None, restore_error] if restore_error else None),
        )
        if setup_error:
            self.termios.tcgetattr.side_effect = setup_error
        self.ioctl = mock.Mock(side_effect=ioctl_error)
        selector = mock.MagicMock()
        selector.__enter__.return_value = selector
        selector.select.return_value = [(None, None)]
        context.enter_context(mock.patch.dict(sys.modules, {
            "termios": self.termios, "fcntl": SimpleNamespace(ioctl=self.ioctl),
        }))
        context.enter_context(mock.patch.object(sys, "platform", "linux"))
        context.enter_context(mock.patch.object(Path, "resolve", lambda path, **kwargs: path))
        context.enter_context(mock.patch.object(Path, "stat", return_value=SimpleNamespace(st_mode=stat.S_IFCHR)))
        context.enter_context(mock.patch.object(radar, "CaptureLog", return_value=self.log))
        for name, value in (("O_NOCTTY", 0x100), ("O_NONBLOCK", 0x800), ("O_ACCMODE", 3)):
            context.enter_context(mock.patch.object(radar.os, name, value, create=True))
        self.open = context.enter_context(mock.patch.object(radar.os, "open", return_value=777))
        self.close = context.enter_context(mock.patch.object(radar.os, "close", side_effect=close_error))
        self.read = context.enter_context(mock.patch.object(radar.os, "read", side_effect=read_error))
        context.enter_context(mock.patch.object(selectors, "DefaultSelector", return_value=selector))
        context.enter_context(mock.patch.object(radar.time, "monotonic", side_effect=[0, 0, 0] if read_error else [0, 2]))

    def capture(self):
        return radar.capture_uart(Path("/dev/synthetic-tty"), session_id="synthetic",
                                  firmware_label="unknown", seconds=1)

    def test_tty_setup_error_is_recorded_and_fd_log_are_closed(self):
        failure = SyntheticTermiosError("synthetic setup failure")
        self.tty(setup_error=failure)
        with self.assertRaises(SyntheticTermiosError) as caught:
            self.capture()
        self.assertIs(caught.exception, failure)
        self.close.assert_called_once_with(777)
        self.log.close.assert_called_once()
        self.read.assert_not_called()
        self.assertEqual(self.events[-1]["error_stage"], "configuring_uart")
        self.assertEqual(self.events[-1]["status"], "capture_failed")

    def test_exclusive_tty_ioctl_failure_records_error_and_closes_resources(self):
        failure = OSError("synthetic exclusive ioctl failure")
        self.tty(ioctl_error=failure)
        with self.assertRaises(OSError) as caught:
            self.capture()
        self.assertIs(caught.exception, failure)
        self.termios.tcgetattr.assert_not_called()
        self.termios.tcsetattr.assert_not_called()
        self.close.assert_called_once_with(777)
        self.log.close.assert_called_once()
        self.assertEqual(self.events[-1]["error_stage"], "configuring_uart")

    def test_read_failure_survives_restore_and_close_failures(self):
        failure = OSError("synthetic read failure")
        self.tty(read_error=failure, restore_error=SyntheticTermiosError("synthetic restore failure"),
                 close_error=OSError("synthetic close failure"))
        with self.assertRaises(OSError) as caught:
            self.capture()
        self.assertIs(caught.exception, failure)
        self.close.assert_called_once_with(777)
        self.log.close.assert_called_once()
        end = self.events[-1]
        self.assertEqual(end["error_stage"], "receiving")
        self.assertEqual(end["error_message"], "synthetic read failure")
        self.assertEqual([item["stage"] for item in end["cleanup_errors"]], ["restoring_uart", "closing_uart"])

    def test_restore_failure_cannot_report_successful_capture(self):
        failure = SyntheticTermiosError("synthetic restore failure")
        self.tty(restore_error=failure)
        with self.assertRaises(SyntheticTermiosError) as caught:
            self.capture()
        self.assertIs(caught.exception, failure)
        self.assertTrue(self.events[-1]["capture_complete"])
        self.assertEqual(self.events[-1]["error_stage"], "restoring_uart")
        self.assertEqual(self.events[-1]["status"], "capture_failed")
        self.close.assert_called_once_with(777)
        self.log.close.assert_called_once()

    def test_nas_end_write_and_log_close_errors_do_not_mask_read_failure(self):
        failure = OSError("synthetic read failure")
        self.tty(read_error=failure, end_error=OSError("synthetic NAS failure"),
                 log_close_error=OSError("synthetic log close failure"))
        with self.assertRaises(OSError) as caught:
            self.capture()
        self.assertIs(caught.exception, failure)
        self.close.assert_called_once_with(777)
        self.log.close.assert_called_once()

    def test_uart_descriptor_is_read_only_and_no_transmit_ioctl_is_used(self):
        self.tty()
        result = self.capture()
        flags = self.open.call_args.args[1]
        self.assertEqual(flags & radar.os.O_ACCMODE, radar.os.O_RDONLY)
        self.ioctl.assert_called_once_with(777, self.termios.TIOCEXCL)
        self.assertEqual(result["status"], "capture_saved_on_nas")

    def test_cli_terminal_error_uses_safe_summary_without_detailed_message(self):
        error = SyntheticTermiosError("synthetic detailed diagnostic")
        script = Path(__file__).resolve().parents[1] / "tools" / "check_radar.py"
        original_path = sys.path[:]
        output = io.StringIO()
        try:
            with mock.patch.object(radar, "preflight_profile", side_effect=error):
                with mock.patch.object(sys, "argv", [str(script)]), redirect_stderr(output):
                    with self.assertRaises(SystemExit) as caught:
                        runpy.run_path(str(script), run_name="__main__")
        finally:
            sys.path[:] = original_path
        self.assertEqual(caught.exception.code, 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result, {"status": "capture_failed", "error_type": "SyntheticTermiosError"})
        self.assertNotIn("detailed diagnostic", output.getvalue())


if __name__ == "__main__":
    unittest.main()
