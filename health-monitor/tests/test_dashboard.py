"""Dashboard projections and HTTP privacy boundary using synthetic records only."""

from contextlib import closing
import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from healthdb import dashboard, store


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "synthetic.sqlite3"
        for name in ("require_nas_path", "require_nas_source"):
            mock = patch("healthdb.store." + name, side_effect=lambda value: Path(value))
            mock.start()
            self.addCleanup(mock.stop)
        self.connection = store.connect(self.path)
        self.addCleanup(self.connection.close)

    def import_record(self, collection, *, metric="Synthetic analyte", value="<0.5", unit="test-unit", source_kind="laboratory", record_id="synthetic-one", method=None):
        observation = {"record_id": record_id, "metric": metric, "value": value, "unit": unit, "source_kind": source_kind, "specimen_at": "2025-01-02T09:10", "reference_interval": {"source_text": "Synthetic source interval"}, "measurement_method": method}
        return store.import_parsed(self.connection, self.path.parent / "original.csv", json.dumps(observation, sort_keys=True).encode(), "test", "synthetic", {"observations": [observation], "metadata": {}, "issues": [], "provenance": {"collection_id": collection, "capture_era": "historical", "acquisition_method": "historical_import"}})

    def test_projection_does_not_double_count_shared_evidence(self):
        self.import_record("one")
        self.import_record("two")
        projected = dashboard.snapshot(self.connection)
        self.assertEqual(projected["summary"]["observations"], 1)
        self.assertEqual(projected["summary"]["laboratory"], 1)
        self.assertEqual(len(projected["records"][0]["provenance"]), 2)

    def test_collection_time_and_bound_survive_projection(self):
        self.import_record("one")
        record = dashboard.snapshot(self.connection)["records"][0]
        self.assertEqual(record["date"], "2025-01-02T09:10")
        self.assertEqual(record["date_basis"], "collection")
        self.assertEqual((record["original_value"], record["numeric_value"], record["qualifier"]), ("<0.5", "0.5", "<"))
        self.assertEqual(record["reference_interval"]["source_text"], "Synthetic source interval")

    def test_origins_units_and_methods_have_distinct_series(self):
        self.import_record("one", record_id="a", value="1", method="method-a")
        self.import_record("one", record_id="b", value="1", method="method-b")
        self.import_record("one", record_id="c", value="1", unit="another-unit")
        self.import_record("one", record_id="d", value="1", source_kind="home_measurement")
        projected = dashboard.snapshot(self.connection)
        self.assertEqual(len(projected["groups"]), 2)
        self.assertEqual(len(projected["records"]), 4)
        self.assertEqual(len({r["source_measure_id"] for r in projected["records"]}), 4)

    def test_source_only_files_are_visible_without_fake_measurements(self):
        store.import_parsed(self.connection, self.path.parent / "original.csv", b"synthetic pending file", "pending", "synthetic", {"observations": [], "metadata": {"observation_status": "source_only"}, "issues": [{"code": "pending", "message": "Review original"}]})
        projected = dashboard.snapshot(self.connection)
        self.assertEqual(projected["summary"]["observations"], 0)
        self.assertEqual(projected["summary"]["source_only_files"], 1)
        self.assertEqual(projected["source_only"][0]["review_state"], "needs_review")
        self.assertEqual(projected["issues"][0]["message"], "Review original")


class DashboardHTTPTests(unittest.TestCase):
    def setUp(self):
        self.server = dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        self.server.allowed_hosts = {"127.0.0.1", "localhost"}
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, method, path, host="localhost"):
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port)) as client:
            client.request(method, path, headers={"Host": host})
            response = client.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def test_frontend_no_cache_and_no_remote_assets(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("no-store", headers["Cache-Control"])
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn(b"https://", body)
        self.assertEqual(self.request("GET", "/app.js")[0], 200)

    def test_host_boundary_and_read_only_methods(self):
        self.assertEqual(self.request("GET", "/api/data", "untrusted.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/data")[0], 405)
        self.assertEqual(self.request("GET", "/../store.py")[0], 404)

    def test_nas_unavailable_returns_no_records_or_fallback(self):
        with patch("healthdb.dashboard.Handler.authenticated", return_value=True), patch("healthdb.dashboard.default_database", side_effect=ValueError("synthetic offline")):
            status, _, body = self.request("GET", "/api/data")
        self.assertEqual(status, 503)
        self.assertNotIn("records", json.loads(body))
        self.assertNotIn(b"synthetic offline", body)

    def test_unauthenticated_clients_cannot_read_data(self):
        with patch("healthdb.dashboard.Handler.authenticated", return_value=False):
            status, headers, body = self.request("GET", "/api/data")
        self.assertEqual(status, 401)
        self.assertNotIn("records", json.loads(body))
        self.assertIn("no-store", headers["Cache-Control"])


if __name__ == "__main__":
    unittest.main()
