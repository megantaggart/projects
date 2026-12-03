"""Read-only home-network dashboard. All records come from verified NAS snapshots."""

from __future__ import annotations

import argparse
import base64
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import hashlib
import secrets
import os
from pathlib import Path
from urllib.parse import urlsplit

from .storage import data_root, default_database, require_nas_path
from .store import read_only
from .measures import project

ASSETS = Path(__file__).parent / "web"


def collector_status(document, now=None):
    """Expose operational health only, without raw errors or radio identifiers."""
    now = now or datetime.now(timezone.utc)
    result = {key: document.get(key) for key in (
        "health", "activity", "last_success_at", "last_failure_at", "backlog_pending", "updated_at")}
    try:
        age = (now - datetime.fromisoformat(document["updated_at"])).total_seconds()
        result["offline"] = not 0 <= age <= 60
    except (KeyError, ValueError, TypeError):
        result["offline"] = True
    return result


def snapshot(connection):
    """Project immutable observations and all provenance without multiplying rows."""
    origins = {}
    source_only = []
    imports = {}
    for row in connection.execute("SELECT * FROM imports ORDER BY id"):
        item = dict(row)
        metadata = json.loads(item.pop("metadata_json"))
        item["source_files"] = sorted({Path(name[0]).name for name in connection.execute("SELECT name FROM source_names WHERE source_id=?", (item["source_id"],))})
        imports[item["id"]] = item
        if metadata.get("observation_status") == "source_only":
            source_only.append({**item, "summary": metadata.get("comparison_summary"), "reason": "Original preserved; readings await reviewed extraction or reconciliation."})
    for row in connection.execute("SELECT import_id,observation_id FROM evidence ORDER BY import_id"):
        origins.setdefault(row["observation_id"], []).append(imports[row["import_id"]])
    records = []
    for row in connection.execute("SELECT * FROM observations ORDER BY id"):
        record = dict(row)
        context = json.loads(record.pop("context_json"))
        record["flags"] = json.loads(record.pop("flags_json"))
        record["device"] = json.loads(record.pop("device_json"))
        record["reference_interval"] = json.loads(record.pop("reference_interval_json")) if record["reference_interval_json"] else None
        record["date"] = record["measured_at"] or record["specimen_at"]
        record["date_basis"] = "measurement" if record["measured_at"] else "collection" if record["specimen_at"] else "unknown"
        record["provenance"] = origins.get(record["id"], [])
        record["notes"] = {key: context[key] for key in ("panel", "reference_text", "laboratory_comment", "source_abnormal_flag", "comments", "collection_time_source") if key in context}
        records.append(record)
    issues = []
    for row in connection.execute("SELECT import_id,detail_json FROM issues ORDER BY id"):
        detail = json.loads(row["detail_json"])
        issues.append({"import_id": row["import_id"], "source_files": imports[row["import_id"]]["source_files"], "collection_id": imports[row["import_id"]]["collection_id"], "code": detail.get("code", "import_issue"), "message": detail.get("message", "Source requires review"), "source_row": detail.get("source_row")})
    raw_count = len(records)
    groups = project(connection, records)
    dates = [record["date"] for record in records if record["date"]]
    summary = {"observations": len(records), "laboratory": sum(record["source_kind"] == "laboratory" for record in records), "sources": connection.execute("SELECT count(*) FROM sources").fetchone()[0], "imports": len(imports), "source_only_files": len({item["source_id"] for item in source_only}), "issues": len(issues), "latest_measurement": max(dates, default=None), "by_origin": dict(Counter(record["source_kind"] for record in records))}
    summary.update(observations=raw_count, display_readings=len(records), calculated=len(records) - raw_count)
    return {"summary": summary, "groups": groups, "records": records, "source_only": source_only, "issues": issues}


class Handler(BaseHTTPRequestHandler):
    server_version = "HealthMonitor"

    def log_message(self, *_):
        # No clinical payload, URLs or browser identifiers in Docker logs.
        pass

    def send_content(self, status, content, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(content)

    def json(self, status, value):
        self.send_content(status, json.dumps(value, ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8")

    def host_allowed(self):
        supplied = self.headers.get("Host", "").split(":")[0].lower()
        return supplied in self.server.allowed_hosts

    def authenticated(self):
        credentials = require_nas_path(data_root() / "dashboard-auth.json")
        config = json.loads(credentials.read_text())
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            username, password = base64.b64decode(header[6:], validate=True).decode().split(":", 1)
            calculated = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(config["salt"]), config["iterations"]).hex()
            return secrets.compare_digest(username, config["username"]) and secrets.compare_digest(calculated, config["password_hash"])
        except (ValueError, UnicodeError):
            return False

    def do_GET(self):
        if not self.host_allowed():
            self.json(403, {"error": "Host not allowed"})
            return
        path = urlsplit(self.path).path
        if path in ("/api/data", "/healthz"):
            try:
                if path == "/api/data" and not self.authenticated():
                    self.json(401, {"error": "Sign in to view your records"})
                    return
                database = default_database()
                with closing(read_only(database)) as connection:
                    if path == "/healthz":
                        connection.execute("SELECT 1 FROM observations LIMIT 1").fetchone()
                        self.json(200, {"status": "ok", "storage": "NAS"})
                        return
                    result = snapshot(connection)
                root = data_root()
                devices = require_nas_path(root / "devices.json")
                result["devices"] = json.loads(devices.read_text()) if devices.exists() else []
                status_path = require_nas_path(root / "devices" / "withings-collector-status.json")
                try:
                    result["scale_capture"] = collector_status(json.loads(status_path.read_text()))
                except (OSError, ValueError):
                    result["scale_capture"] = collector_status({})
                result["snapshot_modified"] = datetime.fromtimestamp(database.stat().st_mtime, timezone.utc).isoformat()
                result["served_at"] = datetime.now(timezone.utc).isoformat()
                self.json(200, result)
            except Exception:
                self.json(503, {"error": "NAS data is unavailable. No local fallback is used."})
            return
        name = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}.get(path)
        if name:
            content_type = {"index.html": "text/html", "app.js": "text/javascript", "style.css": "text/css"}[name]
            self.send_content(200, (ASSETS / name).read_bytes(), content_type + "; charset=utf-8")
        else:
            self.json(404, {"error": "Not found"})

    def do_POST(self):
        self.json(405, {"error": "Dashboard is read-only"})

    do_PUT = do_DELETE = do_PATCH = do_POST


def main():
    from .runtime_guard import protect_process
    protect_process()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.bind, args.port), Handler)
    server.allowed_hosts = set(os.environ.get("HEALTHDB_ALLOWED_HOSTS", "agent.home.arpa,agent,10.10.10.133,127.0.0.1,localhost").lower().split(","))
    server.serve_forever()


if __name__ == "__main__":
    main()
