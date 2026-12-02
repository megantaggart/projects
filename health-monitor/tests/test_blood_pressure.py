"""Synthetic Bluetooth BLS packets only; no device or NAS access."""

from copy import deepcopy
import struct
import unittest

from healthdb.blood_pressure import decode_sfloat, parse_capture, parse_features, parse_measurement
from healthdb.store import prepare


def sfloat(mantissa, exponent=0):
    return struct.pack("<H", ((exponent & 15) << 12) | (mantissa & 4095))


def packet(*, flags=0x1E, status=0, year=2026, map_raw=b"\xff\x07"):
    raw = bytes([flags]) + sfloat(123) + sfloat(78) + map_raw
    if flags & 2:
        raw += struct.pack("<H5B", year, 12, 2, 9, 14, 35)
    if flags & 4:
        raw += sfloat(655, -1)
    if flags & 8:
        raw += b"\xff"
    if flags & 16:
        raw += struct.pack("<H", status)
    return raw


def document(raw):
    return {"capture_id": "synthetic-capture", "device": {"device_id": "synthetic-device", "model": "UA-651BLE"},
            "feature_hex": "1f00", "frames": [{"payload_hex": raw.hex(), "received_at": "2026-12-02T09:15:00+00:00"}]}


class BloodPressureTests(unittest.TestCase):
    def test_sfloat_signed_mantissa_decimal_exponent_and_original_bytes(self):
        self.assertEqual(decode_sfloat(sfloat(-123, -2))["value"], "-1.23")
        self.assertEqual(decode_sfloat(sfloat(123, 2))["value"], "12300")
        self.assertEqual(decode_sfloat(sfloat(1, -8))["value"], "0.00000001")
        value = decode_sfloat(sfloat(655, -1))
        self.assertEqual((value["mantissa"], value["exponent"], value["value"]), (655, -1, "65.5"))
        self.assertEqual(value["raw_hex"], sfloat(655, -1).hex())

    def test_special_sfloat_codes_are_unavailable_never_zero(self):
        for code in (0x07FE, 0x07FF, 0x0800, 0x0801, 0x0802):
            with self.subTest(code=code):
                value = decode_sfloat(struct.pack("<H", code))
                self.assertIsNone(value["value"])
                self.assertIsNotNone(value["special"])
        # The SIG special values have exponent zero, not every same mantissa.
        self.assertEqual(decode_sfloat(b"\xff\x17")["value"], "20470")

    def test_all_optional_fields_status_and_units(self):
        features = parse_features(b"\x1f\x00")
        value = parse_measurement(packet(status=1 | 2 | 4 | 16 | 32), features=features)
        self.assertEqual(value["unit"], "mmHg")
        self.assertEqual(value["timestamp"]["iso"], "2026-12-02T09:14:35")
        self.assertEqual(value["pulse_rate"]["value"], "65.5")
        self.assertEqual(value["user_id"], 255)
        self.assertEqual(value["measurement_status"]["pulse_rate_range"], "below")
        self.assertIn("irregular_pulse_reported", value["quality_flags"])
        self.assertNotIn("afib", str(value).lower())
        self.assertEqual(parse_measurement(packet(flags=1))["unit"], "kPa")

    def test_status_absence_and_unsupported_zero_are_distinct_from_normal(self):
        no_status = parse_measurement(packet(flags=0))
        self.assertIsNone(no_status["measurement_status"])
        value = parse_measurement(packet(), features=parse_features(b"\x00\x00"))
        self.assertFalse(value["measurement_status"]["feature_support"]["irregular_pulse"])
        conflict = parse_measurement(packet(status=4), features=parse_features(b"\x00\x00"))
        self.assertIn("status_feature_conflict_irregular_pulse", conflict["quality_flags"])

    def test_reserved_bits_and_missing_or_extra_bytes_are_visible(self):
        for raw in (b"", packet()[:-1], packet() + b"\x00", b"\x80" + packet(flags=0)[1:]):
            with self.subTest(raw=raw.hex()), self.assertRaises(ValueError):
                parse_measurement(raw)
        value = parse_measurement(packet(status=0x8040))
        self.assertIn("reserved_status_bits", value["quality_flags"])
        self.assertEqual(parse_features(b"\x00\x80")["reserved_bits"], 0x8000)

    def test_unknown_or_invalid_clock_never_becomes_reception_time(self):
        raw = packet(year=0)
        parsed = parse_capture(document(raw), clock_verified=True)
        self.assertTrue(parsed["observations"])
        self.assertTrue(all(item["measured_at"] is None for item in parsed["observations"]))
        invalid = bytearray(packet())
        invalid[9] = 0  # month zero is invalid for the Blood Pressure Service.
        self.assertEqual(parse_measurement(bytes(invalid))["timestamp"]["error"], "invalid_device_timestamp")

    def test_import_adapter_keeps_wire_evidence_no_map_fabrication_and_clock_gate(self):
        raw = packet()
        unverified = parse_capture(document(raw))
        self.assertEqual([item["metric"] for item in unverified["observations"]], ["Systolic", "Diastolic", "Pulse"])
        self.assertTrue(all(item["measured_at"] is None for item in unverified["observations"]))
        self.assertTrue(all(item["context"]["wire"]["raw_hex"] == raw.hex() for item in unverified["observations"]))
        self.assertEqual(unverified["issues"][0]["special"], "nan")
        verified = parse_capture(document(raw), clock_verified=True)
        for item in verified["observations"]:
            self.assertEqual(item["measured_at"], "2026-12-02T09:14:35")
            self.assertNotIn("+00:00", item["measured_at"])
            prepare(item)

    def test_replayed_timestamped_records_link_but_untimed_events_stay_separate(self):
        first = document(packet())
        second = deepcopy(first)
        second["capture_id"] = "another-synthetic-capture"
        second["frames"][0]["received_at"] = "2026-12-03T10:00:00+00:00"
        self.assertEqual(parse_capture(first)["observations"], parse_capture(second)["observations"])
        first = document(packet(flags=0))
        second = deepcopy(first)
        second["capture_id"] = "another-synthetic-capture"
        self.assertNotEqual(parse_capture(first)["observations"][0]["record_id"], parse_capture(second)["observations"][0]["record_id"])
        multiple = document(packet())
        multiple["frames"].append(deepcopy(multiple["frames"][0]))
        identifiers = [item["record_id"] for item in parse_capture(multiple)["observations"]]
        self.assertEqual(len(identifiers), len(set(identifiers)))


if __name__ == "__main__":
    unittest.main()
