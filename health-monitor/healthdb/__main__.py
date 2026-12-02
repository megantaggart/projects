"""Run with python -m healthdb; no camera or analysis dependencies required."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .legacy import parse_legacy
from .store import backup, connect, encode, import_parsed, parse_json, prepare_provenance, read_only
from .storage import data_root, default_database, require_nas_path, require_nas_source


def _add_provenance_arguments(command):
    command.add_argument("--collection-id", help="Preserved source collection; defaults to the source parent directory name")
    command.add_argument("--source-system", help="Original producer or source system")
    command.add_argument(
        "--acquisition-method",
        choices=("historical_import", "pasted_report", "automatic_device", "manual_entry", "unspecified"),
    )
    command.add_argument("--capture-era", choices=("historical", "current", "unspecified"))
    command.add_argument("--review-state", choices=("unreviewed", "source_checked", "needs_review"))


def _import_provenance(args, path, parsed):
    provenance = {}
    if args.command == "import-legacy":
        provenance.update(
            acquisition_method="historical_import",
            source_system="legacy_healthDBrd",
            capture_era="historical",
            review_state="unreviewed",
        )
    provenance.update(parsed.get("provenance", {}))
    provenance.setdefault("collection_id", path.parent.name or "unspecified")
    for field in ("collection_id", "source_system", "acquisition_method", "capture_era", "review_state"):
        supplied = getattr(args, field)
        if supplied is not None:
            provenance[field] = supplied
    return prepare_provenance(provenance, issues=parsed.get("issues", []))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="Database inside the NAS health-monitor directory")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    commands.add_parser("import-withings", help="Import completed NAS BLE weight captures with raw evidence and backups")
    legacy = commands.add_parser("import-legacy", help="Import known original CSV layouts")
    legacy.add_argument("path", type=Path)
    legacy.add_argument("--namespace", default="legacy", help="Logical measurement stream namespace; reuse across equivalent source collections")
    legacy.add_argument("--dry-run", action="store_true")
    _add_provenance_arguments(legacy)
    generic = commands.add_parser("import-json", help="Import explicit observations, including laboratory results")
    generic.add_argument("path", type=Path)
    generic.add_argument("--stream", required=True)
    generic.add_argument("--dry-run", action="store_true")
    _add_provenance_arguments(generic)
    register = commands.add_parser("register-source", help="Retain an original source for review without inventing observations")
    register.add_argument("path", type=Path)
    register.add_argument("--stream", required=True)
    register.add_argument("--reason", default="Source format awaits reviewed extraction")
    register.add_argument("--dry-run", action="store_true")
    _add_provenance_arguments(register)
    compare = commands.add_parser("compare-workbooks", help="Compare preserved workbooks with original archived CSV readings")
    compare.add_argument("paths", type=Path, nargs="+")
    compare.add_argument("--history-dir", type=Path, action="append", required=True)
    compare.add_argument("--output", type=Path, required=True)
    commands.add_parser("status")
    issues = commands.add_parser("issues", help="Write import issues to a NAS review file")
    issues.add_argument("--limit", type=int, default=30)
    issues.add_argument("--output", type=Path, help="Write private issues to a new NAS file")
    copy = commands.add_parser("backup")
    copy.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    args.db = default_database() if args.db is None else require_nas_path(args.db)
    if args.command == "import-withings":
        if args.db != default_database():
            parser.error("import-withings uses the configured NAS database")
        from .withings_import import import_captures
        print(encode(import_captures()))
        return
    if args.command == "backup":
        backup(args.db, args.destination)
        print(encode({"status": "backed_up", "destination": str(args.destination)}))
        return
    if args.command in ("status", "issues"):
        connection = read_only(args.db)
        try:
            if args.command == "status":
                result = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("sources", "imports", "observations", "issues")}
                result["by_source_kind"] = [dict(row) for row in connection.execute("SELECT source_kind, count(*) AS count FROM observations GROUP BY source_kind")]
                result["integrity"] = connection.execute("PRAGMA integrity_check").fetchone()[0]
                print(encode(result))
            else:
                output = require_nas_path(args.output or data_root() / "review" / "import-issues.jsonl")
                output.parent.mkdir(parents=True, exist_ok=True)
                count = 0
                with output.open("x", encoding="utf-8") as handle:
                    for row in connection.execute("SELECT imports.stream, issues.detail_json FROM issues JOIN imports ON imports.id=issues.import_id ORDER BY issues.id LIMIT ?", (max(0, args.limit),)):
                        handle.write(encode({"stream": row[0], "issue": json.loads(row[1])}) + "\n")
                        count += 1
                print(encode({"status": "issues_saved_on_nas", "count": count}))
        finally:
            connection.close()
        return
    if args.command == "init":
        connection = connect(args.db)
        connection.close()
        print(encode({"status": "initialised", "database": str(args.db)}))
        return
    if args.command == "compare-workbooks":
        from .reconcile import compare_workbook
        from .workbook import read_workbook
        output = require_nas_path(args.output)
        if output.exists():
            raise FileExistsError("Comparison output already exists; choose a new NAS filename")
        collections = []
        for directory in args.history_dir:
            directory = require_nas_source(directory)
            observations = []
            for filename in ("BloodPressure.csv", "BodyComposition.csv"):
                source = require_nas_source(directory / filename)
                observations.extend(parse_legacy(source, source.read_bytes())["observations"])
            collections.append({"collection_id": directory.parent.name, "observations": observations})
        results = []
        sources = []
        for path in args.paths:
            path = require_nas_source(path)
            raw = path.read_bytes()
            result = compare_workbook(read_workbook(raw), collections)
            result["source_path"] = str(path)
            results.append(result)
            sources.append((path, raw, result))
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as handle:
            handle.write(encode({"workbooks": results}) + "\n")
        connection = connect(args.db)
        try:
            for path, raw, result in sources:
                parsed = {
                    "observations": [],
                    "metadata": {"observation_status": "source_only", "comparison_report": str(output), "comparison_summary": result["summary"]},
                    "issues": [{"code": "workbook_reconciliation_review", "message": "Review overlap, source columns and units before adding workbook observations."}],
                    "provenance": {"acquisition_method": "historical_import", "source_system": "historical_workbook", "collection_id": "supplied_workbooks", "capture_era": "historical", "review_state": "needs_review"},
                }
                import_parsed(connection, path, raw, f"historical/workbooks/{path.name}", "workbook-source-v1", parsed)
                print(encode({"source": path.name, "summary": result["summary"], "observation_status": "source_only"}))
        finally:
            connection.close()
        return
    args.path = require_nas_source(args.path)
    paths = sorted(args.path.glob("*.csv")) if args.path.is_dir() and args.command == "import-legacy" else [args.path]
    if not paths:
        raise ValueError("No CSV files found")
    connection = None if args.dry_run else connect(args.db)
    try:
        for path in paths:
            path = require_nas_source(path)
            raw = path.read_bytes()
            if args.command == "register-source":
                parsed = {"observations": [], "metadata": {"observation_status": "source_only"}, "issues": [{"code": "source_only", "message": args.reason}]}
            else:
                parsed = parse_legacy(path, raw) if args.command == "import-legacy" else parse_json(raw)
            parsed["provenance"] = _import_provenance(args, path, parsed)
            stream = f"{args.namespace}/{path.name}" if args.command == "import-legacy" else args.stream
            if args.dry_run:
                from .store import prepare
                for observation in parsed["observations"]:
                    prepare(observation)
                result = {"status": "dry_run", "observations": len(parsed["observations"]), "issues": len(parsed["issues"]), "metadata_only": bool(parsed["metadata"]) and not parsed["observations"], "provenance": parsed["provenance"]}
            else:
                result = import_parsed(connection, path, raw, stream, args.command, parsed)
            print(encode(result))
    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        print(f"healthdb: {exc}", file=sys.stderr)
        sys.exit(1)
