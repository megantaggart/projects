"""Independent provenance axes and v1 migration using synthetic snapshots only."""

from contextlib import closing, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from healthdb import store
from healthdb.__main__ import main
from healthdb.legacy import parse_legacy


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="health-monitor-provenance-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.database = self.root / "health.sqlite3"
        for module in ("healthdb.store", "healthdb.__main__"):
            for name in ("require_nas_path", "require_nas_source"):
                guard = mock.patch(f"{module}.{name}", side_effect=lambda path: Path(path).resolve())
                guard.start()
                self.addCleanup(guard.stop)
        self.connection = store.connect(self.database)
        self.addCleanup(self.connection.close)

    def observation(self):
        return {
            "record_id": "synthetic-one", "metric": "synthetic_metric",
            "value": "3.20", "unit": "synthetic-unit", "source_kind": "laboratory",
            "source_row": 2, "source_column": "Synthetic column",
        }

    def import_source(self, provenance=None, *, issues=None, raw=b"synthetic original bytes"):
        parsed = {"observations": [self.observation()], "metadata": {"synthetic": True}, "issues": issues or []}
        if provenance is not None:
            parsed["provenance"] = provenance
        return store.import_parsed(
            self.connection, self.root / "source.csv", raw, "shared-device-stream", "synthetic-parser", parsed,
        )

    def test_provenance_axes_are_independent_of_measurement_origin(self):
        provenance = {
            "acquisition_method": "pasted_report", "source_system": "synthetic laboratory",
            "collection_id": "synthetic archive", "capture_era": "historical", "review_state": "unreviewed",
        }
        self.import_source(provenance)
        row = self.connection.execute("SELECT * FROM observation_provenance").fetchone()
        self.assertEqual(row["source_kind"], "laboratory")
        self.assertEqual(row["stream"], "shared-device-stream")
        self.assertEqual({field: row[field] for field in provenance}, provenance)
        self.assertEqual((row["source_row"], row["source_column"]), (2, "Synthetic column"))

    def test_missing_provenance_stays_unspecified_and_unreviewed(self):
        self.import_source()
        row = self.connection.execute("SELECT * FROM imports").fetchone()
        for field in ("acquisition_method", "source_system", "collection_id", "capture_era"):
            self.assertEqual(row[field], "unspecified")
        self.assertEqual(row["review_state"], "unreviewed")

    def test_two_collections_retain_both_imports_and_share_observation(self):
        self.import_source({"collection_id": "collection-one"})
        result = self.import_source({"collection_id": "collection-two"})
        self.assertEqual(result["new_observations"], 0)
        self.assertEqual(result["linked_observations"], 1)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM sources").fetchone()[0], 1)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM imports").fetchone()[0], 2)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM observations").fetchone()[0], 1)
        rows = self.connection.execute("SELECT observation_id, collection_id FROM observation_provenance ORDER BY import_id").fetchall()
        self.assertEqual([row["collection_id"] for row in rows], ["collection-one", "collection-two"])
        self.assertEqual(rows[0]["observation_id"], rows[1]["observation_id"])
        repeated = self.import_source({"collection_id": "collection-two"})
        self.assertEqual(repeated["status"], "already_imported")

    def test_issues_force_needs_review_even_when_source_checked_requested(self):
        self.import_source({"review_state": "source_checked"}, issues=[{"reason": "synthetic issue"}])
        self.assertEqual(self.connection.execute("SELECT review_state FROM imports").fetchone()[0], "needs_review")

    def test_source_checked_requires_no_parsing_issues(self):
        self.import_source({"review_state": "source_checked"})
        self.assertEqual(self.connection.execute("SELECT review_state FROM imports").fetchone()[0], "source_checked")

    def test_cli_registers_original_without_inventing_observations(self):
        source = self.root / "synthetic-export.csv"
        raw = b"synthetic_header\noriginal without a measurement date\n"
        source.write_bytes(raw)
        arguments = ["--db", str(self.database), "register-source", str(source), "--stream", "synthetic/export", "--collection-id", "synthetic-collection", "--acquisition-method", "historical_import", "--capture-era", "historical"]
        output = io.StringIO()
        with redirect_stdout(output):
            main(arguments + ["--dry-run"])
        self.assertEqual(json.loads(output.getvalue())["status"], "dry_run")
        self.connection.close()
        with redirect_stdout(io.StringIO()):
            main(arguments)
        with closing(store.read_only(self.database)) as saved:
            self.assertEqual(saved.execute("SELECT count(*) FROM observations").fetchone()[0], 0)
            self.assertEqual(saved.execute("SELECT original_bytes FROM sources").fetchone()[0], raw)
            row = saved.execute("SELECT * FROM imports").fetchone()
            self.assertEqual(row["review_state"], "needs_review")
            self.assertEqual(json.loads(row["metadata_json"])["observation_status"], "source_only")

    def test_invalid_provenance_is_rejected_before_any_import_changes(self):
        invalid_values = (
            {"acquisition_method": "csv"}, {"source_system": " "}, {"collection_id": ""},
            {"capture_era": "today"}, {"review_state": "validated"}, {"source_system": []},
            {"unknown_field": "synthetic"},
        )
        for provenance in invalid_values:
            with self.subTest(provenance=provenance):
                with self.assertRaises(ValueError):
                    self.import_source(provenance)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM sources").fetchone()[0], 0)

    def test_json_preserves_explicit_provenance_without_inventing_missing_fields(self):
        provenance = {"collection_id": "unspecified", "capture_era": "historical"}
        parsed = store.parse_json(json.dumps({"observations": [self.observation()], "provenance": provenance}).encode())
        self.assertEqual(parsed["provenance"], provenance)
        for invalid in (None, [], "synthetic", {"review_state": "invalid"}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    store.parse_json(json.dumps({"observations": [], "provenance": invalid}).encode())

    def cli(self, *arguments):
        output = io.StringIO()
        with redirect_stdout(output):
            main(["--db", str(self.database), *map(str, arguments)])
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def test_cli_document_provenance_is_preserved_and_explicit_flags_override(self):
        self.connection.close()
        source = self.root / "synthetic.json"
        provenance = {
            "acquisition_method": "pasted_report", "source_system": "document-system",
            "collection_id": "document-collection", "capture_era": "historical", "review_state": "source_checked",
        }
        source.write_text(json.dumps({"observations": [self.observation()], "provenance": provenance}), encoding="utf-8")
        self.cli("import-json", source, "--stream", "synthetic-stream", "--source-system", "cli-system", "--collection-id", "cli-collection")
        with closing(store.read_only(self.database)) as reader:
            row = reader.execute("SELECT * FROM imports").fetchone()
            expected = provenance | {"source_system": "cli-system", "collection_id": "cli-collection"}
            self.assertEqual({field: row[field] for field in expected}, expected)

    def test_legacy_cli_defaults_keep_origin_separate_from_acquisition(self):
        source = self.root / "synthetic.csv"
        source.write_text("Date,Haemoglobin(example-unit)\n01/12/2026,3.20\n", encoding="utf-8")
        result = self.cli("import-legacy", source, "--dry-run")[0]
        self.assertEqual(result["provenance"], {
            "acquisition_method": "historical_import", "source_system": "legacy_healthDBrd",
            "collection_id": self.root.name, "capture_era": "historical", "review_state": "unreviewed",
        })
        observation = parse_legacy(source, source.read_bytes())["observations"][0]
        self.assertEqual(observation["source_kind"], "home_measurement")
        self.assertEqual(observation["value_origin"], "unknown")

    def test_cli_dry_run_validates_choices_and_preserves_document_unspecified(self):
        source = self.root / "synthetic.json"
        source.write_text(json.dumps({"observations": [], "provenance": {"collection_id": "unspecified"}}), encoding="utf-8")
        result = self.cli("import-json", source, "--stream", "synthetic", "--dry-run", "--acquisition-method", "automatic_device", "--capture-era", "current")[0]
        self.assertEqual(result["provenance"]["collection_id"], "unspecified")
        self.assertEqual(result["provenance"]["acquisition_method"], "automatic_device")
        self.assertEqual(result["provenance"]["capture_era"], "current")

    def create_v1_fixture(self, path):
        with closing(sqlite3.connect(":memory:")) as old:
            # Unchanged tables use the current definition; imports is replaced
            # with its exact former v1 shape and uniqueness constraint.
            old.executescript(store.SCHEMA)
            old.executescript("""
                DROP VIEW observation_provenance;
                DROP TABLE imports;
                CREATE TABLE imports (
                    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
                    stream TEXT NOT NULL, parser TEXT NOT NULL, parser_version TEXT NOT NULL,
                    imported_at TEXT NOT NULL, metadata_json TEXT NOT NULL,
                    UNIQUE (source_id, stream, parser, parser_version)
                );
            """)
            raw = b"synthetic v1 original"
            old.execute("INSERT INTO sources VALUES (5, ?, ?, 'synthetic-import-time')", (hashlib.sha256(raw).hexdigest(), raw))
            old.execute("INSERT INTO source_names VALUES (5, 'synthetic-original.csv')")
            metadata = '{"synthetic_metadata":"keep exactly"}'
            old.execute("INSERT INTO imports VALUES (17, 5, 'shared-device-stream', 'synthetic-parser', ?, 'synthetic-import-time', ?)", (store.PARSER_VERSION, metadata))
            old.execute("""INSERT INTO observations
                (id,stream,record_id,source_kind,metric,original_value,value_type,time_precision,device_json,context_json,flags_json,value_origin)
                VALUES (23,'shared-device-stream','v1-record','home_measurement','synthetic_metric','3.20','numeric','unknown','{}','{}','[]','unknown')""")
            old.execute("INSERT INTO evidence VALUES (17,23,2,'Synthetic column')")
            old.execute("INSERT INTO issues VALUES (29,17,?)", ('{"reason":"synthetic v1 issue"}',))
            old.execute("PRAGMA user_version = 1")
            old.commit()
            path.write_bytes(old.serialize())
        return raw, metadata

    def test_v1_migration_preserves_ids_originals_metadata_and_evidence(self):
        database = self.root / "synthetic-v1.sqlite3"
        raw, metadata = self.create_v1_fixture(database)
        with closing(store.connect(database)) as migrated:
            self.assertEqual(migrated.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(migrated.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(tuple(migrated.execute("SELECT id, original_bytes FROM sources").fetchone()), (5, raw))
            row = migrated.execute("SELECT * FROM imports").fetchone()
            self.assertEqual((row["id"], row["source_id"], row["metadata_json"]), (17, 5, metadata))
            self.assertEqual(row["review_state"], "needs_review")
            self.assertEqual(row["collection_id"], "unspecified")
            self.assertEqual(tuple(migrated.execute("SELECT * FROM evidence").fetchone()), (17, 23, 2, "Synthetic column"))
            self.assertEqual(migrated.execute("SELECT id FROM issues").fetchone()[0], 29)
            self.assertEqual(migrated.execute("SELECT observation_id FROM observation_provenance").fetchone()[0], 23)
        with closing(store.connect(database)) as reopened:
            self.assertEqual(reopened.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(reopened.execute("SELECT count(*) FROM imports").fetchone()[0], 1)

    def test_failed_migration_snapshot_preserves_original_v1_file(self):
        database = self.root / "synthetic-v1.sqlite3"
        self.create_v1_fixture(database)
        before = database.read_bytes()
        with mock.patch.object(store.os, "replace", side_effect=OSError("synthetic migration write failure")):
            with self.assertRaises(OSError):
                store.connect(database)
        self.assertEqual(database.read_bytes(), before)
        with closing(store.connect(database)) as retried:
            self.assertEqual(retried.execute("PRAGMA user_version").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
