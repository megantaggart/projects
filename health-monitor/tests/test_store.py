"""Source preservation and import invariants using only synthetic records."""

import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from healthdb import store
from healthdb.__main__ import main


class StoreTests(unittest.TestCase):
    def setUp(self):
        # Synthetic fixtures only: production APIs have no local-storage bypass.
        for name in ("healthdb.store.require_nas_path", "healthdb.store.require_nas_source", "healthdb.__main__.require_nas_path", "healthdb.__main__.require_nas_source"):
            guard = patch(name, side_effect=lambda path: Path(path))
            guard.start()
            self.addCleanup(guard.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "health.sqlite3"
        self.connection = store.connect(self.database)
        self.addCleanup(self.connection.close)

    def observation(self, record_id="one", **changes):
        record = {
            "record_id": record_id,
            "metric": "synthetic_measurement",
            "value": "3.20",
            "unit": "example-unit",
            "source_kind": "home",
            "measured_at": "2026-12-01T09:10:11+00:00",
            "source_row": 2,
            "source_column": "Synthetic",
        }
        record.update(changes)
        return record

    def import_records(self, records, raw=b"synthetic source one\r\n", **changes):
        arguments = {
            "connection": self.connection,
            "path": self.root / "source.csv",
            "raw": raw,
            "stream": "test/synthetic",
            "parser": "test-parser",
            "parsed": {"observations": records, "metadata": {}, "issues": []},
        }
        arguments.update(changes)
        return store.import_parsed(**arguments)

    def counts(self):
        return {
            table: self.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("sources", "source_names", "imports", "observations", "evidence", "issues")
        }

    def test_exact_file_deduplicates_and_retains_alternate_filename(self):
        first = self.import_records([self.observation()])
        second = self.import_records(
            [self.observation()], path=self.root / "renamed-copy.csv"
        )
        self.assertEqual(first["new_observations"], 1)
        self.assertEqual(second["status"], "already_imported")
        self.assertEqual(self.counts(), {
            "sources": 1, "source_names": 2, "imports": 1,
            "observations": 1, "evidence": 1, "issues": 0,
        })

    def test_appended_source_version_links_overlap_without_duplicate_reading(self):
        self.import_records([self.observation()])
        result = self.import_records(
            [self.observation(), self.observation("two", value="4.10", source_row=3)],
            raw=b"synthetic source one\r\nsynthetic source two\r\n",
        )
        self.assertEqual(result["new_observations"], 1)
        self.assertEqual(result["linked_observations"], 1)
        self.assertEqual(self.counts()["observations"], 2)
        self.assertEqual(self.counts()["sources"], 2)
        self.assertEqual(self.counts()["evidence"], 3)

    def test_same_record_id_in_different_stream_is_independent(self):
        self.import_records([self.observation()])
        result = self.import_records(
            [self.observation(value="5.20")], stream="test/other-device"
        )
        self.assertEqual(result["new_observations"], 1)
        self.assertEqual(self.counts()["observations"], 2)
        self.assertEqual(self.counts()["sources"], 1)

    def test_conflicting_stable_id_rolls_back_new_source_and_prior_new_rows(self):
        self.import_records([self.observation()])
        before = self.counts()
        with self.assertRaisesRegex(ValueError, "Stable record ID conflicts"):
            self.import_records(
                [self.observation("two"), self.observation(value="9.99")],
                raw=b"changed source that must roll back",
            )
        self.assertEqual(self.counts(), before)
        value = self.connection.execute(
            "SELECT original_value FROM observations WHERE record_id='one'"
        ).fetchone()[0]
        self.assertEqual(value, "3.20")

    def test_invalid_late_record_cannot_partially_import_file(self):
        with self.assertRaises(ValueError):
            self.import_records([
                self.observation(),
                self.observation("two", measured_at="2026-02-30"),
            ])
        self.assertTrue(all(count == 0 for count in self.counts().values()))

    def test_original_bytes_are_preserved_exactly_with_issue_and_metadata(self):
        raw = b"\xef\xbb\xbfheader\r\nvalue,\x80\r\n"
        metadata = {"report_id": "synthetic-report", "source_encoding": "preserve-bytes"}
        issue = {"row": 4, "reason": "missing_value"}
        self.import_records(
            [self.observation()], raw=raw,
            parsed={"observations": [self.observation()], "metadata": metadata, "issues": [issue]},
        )
        self.assertEqual(self.connection.execute(
            "SELECT original_bytes FROM sources"
        ).fetchone()[0], raw)
        self.assertEqual(json.loads(self.connection.execute(
            "SELECT metadata_json FROM imports"
        ).fetchone()[0]), metadata)
        self.assertEqual(json.loads(self.connection.execute(
            "SELECT detail_json FROM issues"
        ).fetchone()[0]), issue)

    def test_zero_bound_qualifier_and_category_remain_distinct(self):
        self.import_records([
            self.observation("zero", value="0"),
            self.observation("bound", value="<0.10"),
            self.observation("category", value="trace", value_type="category", unit=None),
            self.observation("unknown-bound", value="LO"),
        ])
        records = {
            row["record_id"]: row
            for row in self.connection.execute("SELECT * FROM observations")
        }
        self.assertEqual(records["zero"]["numeric_value"], "0")
        self.assertEqual(records["zero"]["qualifier"], "=")
        self.assertEqual(records["bound"]["original_value"], "<0.10")
        self.assertEqual(records["bound"]["numeric_value"], "0.10")
        self.assertEqual(records["bound"]["qualifier"], "<")
        self.assertEqual(records["category"]["value_type"], "category")
        self.assertIsNone(records["category"]["numeric_value"])
        self.assertEqual(records["unknown-bound"]["value_type"], "text")
        self.assertIsNone(records["unknown-bound"]["numeric_value"])

    def test_missing_value_is_rejected_instead_of_synthesizing_zero(self):
        for missing in (None, "", "   "):
            with self.subTest(missing=missing):
                with self.assertRaises(ValueError):
                    self.import_records([self.observation(value=missing)])
        self.assertEqual(self.counts()["observations"], 0)

    def test_unknown_time_and_units_are_flagged_without_guessing(self):
        self.import_records([
            self.observation("unknown", measured_at=None, unit=None),
            self.observation("date", measured_at="2026-12-01"),
            self.observation("local", measured_at="2026-12-01T09:10"),
        ])
        records = {row["record_id"]: row for row in self.connection.execute("SELECT * FROM observations")}
        self.assertIsNone(records["unknown"]["measured_at"])
        self.assertEqual(records["unknown"]["time_precision"], "unknown")
        self.assertIn("measurement_time_unknown", json.loads(records["unknown"]["flags_json"]))
        self.assertIn("unit_unknown", json.loads(records["unknown"]["flags_json"]))
        self.assertEqual(records["date"]["time_precision"], "date")
        self.assertIsNone(records["date"]["timezone_offset"])
        self.assertEqual(records["local"]["time_precision"], "minute")
        self.assertIn("timezone_unknown", json.loads(records["local"]["flags_json"]))

    def test_json_preserves_decimal_strings_and_rejects_duplicate_record_ids(self):
        value = "0.12345678901234567890123456789"
        raw = json.dumps({"observations": [self.observation(value=value)]}).encode()
        parsed = store.parse_json(raw)
        self.import_records(parsed["observations"], raw=raw, parsed=parsed)
        stored = self.connection.execute("SELECT numeric_value FROM observations").fetchone()[0]
        self.assertEqual(stored, value)
        duplicate = json.dumps({"observations": [self.observation(), self.observation()]}).encode()
        with self.assertRaises(ValueError):
            store.parse_json(duplicate)

    def test_nonfinite_json_and_numeric_values_do_not_enter_database(self):
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                with self.assertRaises(ValueError):
                    store.parse_json(('{"observations": [], "metadata": ' + constant + '}').encode())
        with self.assertRaises(ValueError):
            self.import_records([self.observation(value="LO", qualifier="<", numeric_value="NaN")])
        self.assertEqual(self.counts()["observations"], 0)

    def test_json_rejects_nonobject_observations_with_validation_error(self):
        for invalid in (None, [], "observation", 3):
            with self.subTest(invalid=invalid):
                raw = json.dumps({"observations": [invalid]}).encode()
                with self.assertRaisesRegex(ValueError, "observation must be an object"):
                    store.parse_json(raw)

    def test_json_rejects_unhashable_and_nonstring_record_ids(self):
        for invalid_id in ([], {}, 42, None, ""):
            with self.subTest(record_id=invalid_id):
                raw = json.dumps({"observations": [self.observation(record_id=invalid_id)]}).encode()
                with self.assertRaisesRegex(ValueError, "record_id must be a nonempty string"):
                    store.parse_json(raw)

    def test_json_rejects_duplicate_fields_including_nested_objects(self):
        documents = (
            b'{"observations": [], "observations": []}',
            b'{"observations": [], "metadata": {"report_id": "first", "report_id": "second"}}',
            b'{"observations": [{"record_id": "first", "record_id": "second"}]}',
        )
        for raw in documents:
            with self.subTest(document=raw):
                with self.assertRaisesRegex(ValueError, "Duplicate JSON field"):
                    store.parse_json(raw)

    def test_explicit_numeric_qualifier_is_preserved_and_equal_boundary_is_consistent(self):
        observation = self.observation(value="3.20", qualifier="<", numeric_value="3.200")
        raw = json.dumps({"observations": [observation]}).encode()
        parsed = store.parse_json(raw)
        self.import_records(parsed["observations"], raw=raw, parsed=parsed)
        saved = self.connection.execute("SELECT * FROM observations").fetchone()
        self.assertEqual(saved["original_value"], "3.20")
        self.assertEqual(saved["numeric_value"], "3.20")
        self.assertEqual(saved["qualifier"], "<")

    def test_conflicting_inline_and_explicit_numeric_qualifiers_are_rejected(self):
        observation = self.observation(value="<3.20", qualifier=">")
        raw = json.dumps({"observations": [observation]}).encode()
        with self.assertRaisesRegex(ValueError, "Conflicting numeric qualifiers"):
            store.parse_json(raw)
        self.assertEqual(self.counts()["observations"], 0)

    def test_conflicting_numeric_value_cannot_replace_source_boundary(self):
        for original in ("3.20", "<3.20"):
            with self.subTest(original=original):
                observation = self.observation(value=original, numeric_value="7.10")
                raw = json.dumps({"observations": [observation]}).encode()
                with self.assertRaisesRegex(ValueError, "numeric_value conflicts"):
                    store.parse_json(raw)
        self.assertEqual(self.counts()["observations"], 0)

    def test_backup_contains_committed_source_blobs_and_full_lab_metadata(self):
        raw = b"synthetic laboratory source\r\n"
        reference = {"lower": "1.00", "upper": "4.00", "unit": "example-unit", "text": "lab interval"}
        laboratory = self.observation(
            source_kind="laboratory", specimen_at="2026-11-30T10:00:00+00:00",
            report_issued_at="2026-12-01T08:00:00+00:00", specimen_type="Synthetic specimen",
            measurement_method="Synthetic assay", value_origin="direct",
            report_id="example-report", reference_interval=reference,
            device={"laboratory": "Synthetic Lab"},
            context={"dose_time": "unknown"},
        )
        self.import_records([laboratory], raw=raw)
        # A separate connection used by backup must see only the committed state.
        self.connection.execute("INSERT INTO source_names VALUES (1, 'uncommitted-name')")
        destination = self.root / "backup.sqlite3"
        store.backup(self.database, destination)
        self.connection.rollback()
        with contextlib.closing(sqlite3.connect(destination)) as saved:
            saved.row_factory = sqlite3.Row
            self.assertEqual(saved.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(saved.execute("SELECT original_bytes FROM sources").fetchone()[0], raw)
            self.assertEqual(saved.execute("SELECT count(*) FROM source_names").fetchone()[0], 1)
            record = saved.execute("SELECT * FROM observations").fetchone()
            self.assertEqual(record["source_kind"], "laboratory")
            self.assertEqual(record["report_id"], "example-report")
            self.assertEqual(record["specimen_at"], "2026-11-30T10:00:00+00:00")
            self.assertEqual(record["report_issued_at"], laboratory["report_issued_at"])
            self.assertEqual(record["specimen_type"], "Synthetic specimen")
            self.assertEqual(record["measurement_method"], "Synthetic assay")
            self.assertEqual(record["value_origin"], "direct")
            self.assertEqual(json.loads(record["reference_interval_json"]), reference)
            self.assertEqual(json.loads(record["device_json"]), laboratory["device"])
            self.assertEqual(json.loads(record["context_json"]), laboratory["context"])
            self.assertEqual(saved.execute("SELECT count(*) FROM evidence").fetchone()[0], 1)

    def test_backup_cannot_overwrite_existing_file_or_live_database(self):
        destination = self.root / "existing.sqlite3"
        destination.write_bytes(b"existing-backup")
        with self.assertRaises(FileExistsError):
            store.backup(self.database, destination)
        self.assertEqual(destination.read_bytes(), b"existing-backup")
        with self.assertRaises(ValueError):
            store.backup(self.database, self.database)

    def test_cli_json_dry_run_validates_without_creating_database(self):
        source = self.root / "example.json"
        source.write_text(json.dumps({"observations": [self.observation()]}), encoding="utf-8")
        absent_database = self.root / "dry-run-only.sqlite3"
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            main(["--db", str(absent_database), "import-json", str(source), "--stream", "synthetic", "--dry-run"])
        self.assertFalse(absent_database.exists())
        self.assertEqual(json.loads(output.getvalue())["status"], "dry_run")


if __name__ == "__main__":
    unittest.main()
