import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from healthdb.legacy import parse_legacy


class LegacyImportTests(unittest.TestCase):
    def parse(self, text, name="readings.csv"):
        return parse_legacy(Path(name), text.encode("utf-8"))

    def test_explicit_day_first_and_date_precision(self):
        result = self.parse("Date,Systolic(mmHg)\n03/04/2025,123\n4/5/2025 06:07,124\n")
        first, second = result["observations"]
        self.assertEqual(first["measured_at"], "2025-04-03")
        self.assertIn("date_only", first["flags"])
        self.assertEqual(second["measured_at"], "2025-05-04T06:07")
        self.assertIn("timezone_unknown", second["flags"])
        self.assertEqual(first["unit"], "mmHg")

    def test_no_silent_missing_measurement_or_zero(self):
        result = self.parse("Date,Steps(steps),Sleep(h:mm),SpO2(%)\n1/2/2025,0,6:23,\n2/2/2025,5,6:21\n")
        self.assertEqual(len(result["observations"]), 2)
        self.assertEqual(result["observations"][0]["numeric_value"], "0")
        self.assertEqual(result["observations"][1]["value"], "6:23")
        self.assertEqual(result["issues"][0]["code"], "row_width")
        self.assertEqual(result["issues"][0]["raw_row"], ["2/2/2025", "5", "6:21"])
        self.assertEqual(result["issues"][0]["original_timestamp"], "2/2/2025")

    def test_trailing_comment_only_can_be_absent(self):
        result = self.parse("Date,Temperature(C),Comments\n1/2/2025,36.7\n")
        self.assertEqual(len(result["observations"]), 1)
        self.assertEqual(result["observations"][0]["context"]["raw_row"], ["1/2/2025", "36.7"])
        self.assertIn("trailing_comments_absent", result["observations"][0]["flags"])

    def test_camera_readings_remain_categories_and_bad_width_is_visible(self):
        result = self.parse("timestamp,name,value,units\n2025-10-01T12:00:00,protein,0.31,g/L\n2025-10-01T12:00:00,nitrite,Neg,\n2025-10-01T12:00:00,creatinine,8,,mmol/L\n", "strip_measurements.csv")
        self.assertEqual(len(result["observations"]), 2)
        for observation in result["observations"]:
            self.assertEqual(observation["value_type"], "category")
            self.assertIsNone(observation["numeric_value"])
            self.assertEqual(observation["source_kind"], "urine_strip_camera")
        self.assertEqual(result["issues"][0]["source_row"], 4)

    def test_bounded_values_do_not_become_exact_numbers(self):
        result = self.parse('Date,"Ketones(mmol/L), LO is <0.1",Glucose(mmol/L),Protein(g/L)\n1/2/2025,LO,LO,<0.2\n')
        ketones, glucose, protein = result["observations"]
        self.assertEqual((ketones["numeric_value"], ketones["qualifier"]), ("0.1", "<"))
        self.assertEqual(ketones["value_type"], "numeric")
        self.assertIsNone(glucose["numeric_value"])
        self.assertEqual(glucose["qualifier"], "LO")
        self.assertEqual(protein["qualifier"], "<")
        self.assertEqual(protein["value"], "<0.2")

    def test_bounds_and_original_precision_survive_sqlite_import(self):
        from healthdb.store import connect, import_parsed
        raw = ('Date,"Ketones(mmol/L), LO is <0.12345678901234567890",'
               '"Glucose(mmol/L), HI is >=100.000000000000000001",Protein(g/L)\n'
               '1/2/2025 10:15,LO,HI,<0.200000000000000001\n').encode("utf-8")
        path = Path("readings.csv")
        parsed = parse_legacy(path, raw)
        with TemporaryDirectory() as temporary, patch("healthdb.store.require_nas_path", side_effect=lambda value: Path(value)), patch("healthdb.store.require_nas_source", side_effect=lambda value: Path(value)):
            connection = connect(Path(temporary) / "health.sqlite")
            try:
                imported = import_parsed(connection, path, raw, "test-home", "legacy", parsed)
                self.assertEqual(imported["new_observations"], 3)
                rows = connection.execute("SELECT original_value, numeric_value, qualifier, time_precision FROM observations ORDER BY id").fetchall()
                self.assertEqual([tuple(row) for row in rows], [
                    ("LO", "0.12345678901234567890", "<", "minute"),
                    ("HI", "100.000000000000000001", ">=", "minute"),
                    ("<0.200000000000000001", "0.200000000000000001", "<", "minute"),
                ])
            finally:
                connection.close()

    def test_identity_survives_append_and_insertion_preserving_duplicates(self):
        old = self.parse("Date,Weight(kg)\n1/2/2025,70\n1/2/2025,70\n")
        updated = self.parse("Date,Weight(kg)\n31/1/2025,71\n1/2/2025,70\n1/2/2025,70\n2/2/2025,69\n")
        before = [o["record_id"] for o in old["observations"]]
        after = [o["record_id"] for o in updated["observations"]]
        self.assertEqual(before, after[1:3])
        self.assertNotEqual(before[0], before[1])

    def test_static_profile_and_empty_file(self):
        result = self.parse("field,value,units\nheight,170,cm\n", "myinfo.csv")
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["metadata"]["static_rows"][0]["values"]["field"], "height")
        self.assertEqual(self.parse("", "KetoMojo.csv")["issues"][0]["code"], "empty_file")

    def test_timestamp_repair_is_explicit_and_invalid_time_rejected(self):
        result = self.parse("Date,Steps(steps)\n18/10/2025. 1739,10\n18/10/2025. 2560,11\n31/02/2025,12\n")
        self.assertEqual(len(result["observations"]), 1)
        self.assertEqual(result["observations"][0]["measured_at"], "2025-10-18T17:39")
        self.assertIn("timestamp_repaired", result["observations"][0]["flags"])
        self.assertEqual([i["code"] for i in result["issues"]], ["timestamp_repaired", "invalid_date", "invalid_date"])


if __name__ == "__main__":
    unittest.main()
