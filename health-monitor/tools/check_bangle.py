"""Code-only SSH wrapper for bounded Bangle checks on the prepared radio host.

Default is an idle NAS preflight, not discovery, pairing or installation.
Identifiers, raw replies and review files never return to this machine.
"""

import argparse
import json
from pathlib import Path
import shlex
import subprocess


def bounded_capture_seconds(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('capture-seconds must be an integer between 1 and 1200') from None
    if not 1 <= number <= 1200:
        raise argparse.ArgumentTypeError('capture-seconds must be between 1 and 1200')
    return number


REMOTE = r'''
import hashlib, json, os, pathlib, subprocess, sys
payload = json.load(sys.stdin)
namespace = {'__name__': 'nas_storage_bootstrap'}
exec(payload['files']['storage.py'], namespace)
root, guard = namespace['data_root'](), namespace['require_nas_path']
identity = hashlib.sha256(json.dumps(payload['files'], sort_keys=True).encode()).hexdigest()[:16]
code_root = guard(root / 'devices' / 'bangle2' / 'code' / identity)
package = guard(code_root / 'healthdb')
package.mkdir(parents=True, exist_ok=True)
allowed_files = {'__init__.py', 'storage.py', 'bluetooth_adapter.py', 'bangle.py', 'bangle_transport.py', 'bangle_capture.py'}
assert set(payload['files']) == allowed_files
for name, source in payload['files'].items():
    destination = guard(package / name)
    if destination.exists():
        assert destination.read_text(encoding='utf-8') == source
    else:
        with destination.open('x', encoding='utf-8') as handle:
            handle.write(source)
            handle.flush()
            os.fsync(handle.fileno())
arguments = payload['arguments']
allowed = {'--prepare-profile', '--discover', '--capture', '--export-backlog', '--scan-seconds', '--capture-seconds', '--reconnects'}
assert all(value in allowed or (value.isdigit() and 0 <= int(value) <= 1200) for value in arguments)
assert type(payload['timeout']) is int and 1 <= payload['timeout'] <= 3000
environment = dict(os.environ, PYTHONPATH=str(code_root), PYTHONDONTWRITEBYTECODE='1')
result = subprocess.run(['/home/megan/projects/health-monitor-reader/.venv/bin/python', '-m', 'healthdb.bangle_capture', *arguments],
                        env=environment, capture_output=True, timeout=payload['timeout'])
logs = guard(root / 'devices' / 'bangle2')
logs.mkdir(parents=True, exist_ok=True)
def private_log(name, raw):
    with guard(logs / name).open('wb') as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
private_log('last-check.stderr.log', result.stderr)
try:
    summary = json.loads(result.stdout)
    assert set(summary) == {'status', 'details_saved_on_nas'}
    assert summary['status'] in {'preflight_ready', 'dependencies_missing', 'profile_prepared', 'discovery_saved',
                                  'capture_saved', 'idle_identified', 'capture_failed', 'reconnect_limit_reached', 'check_failed'}
    assert isinstance(summary['details_saved_on_nas'], bool)
except Exception:
    private_log('last-check.stdout.log', result.stdout)
    summary = {'status': 'check_failed', 'details_saved_on_nas': True}
print(json.dumps(summary))
raise SystemExit(result.returncode)
'''


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare-profile", action="store_true")
    modes.add_argument("--discover", action="store_true")
    modes.add_argument("--capture", action="store_true")
    parser.add_argument("--export-backlog", action="store_true")
    parser.add_argument("--scan-seconds", type=int, default=15, choices=range(1, 121))
    parser.add_argument("--capture-seconds", type=bounded_capture_seconds, default=30, metavar="1..1200")
    parser.add_argument("--reconnects", type=int, default=1, choices=range(0, 2))
    args = parser.parse_args(argv)
    if args.export_backlog and not args.capture:
        parser.error("--export-backlog requires --capture")
    arguments = ["--scan-seconds", str(args.scan_seconds), "--capture-seconds", str(args.capture_seconds),
                 "--reconnects", str(args.reconnects)]
    for name in ("prepare_profile", "discover", "capture", "export_backlog"):
        if getattr(args, name):
            arguments.append("--" + name.replace("_", "-"))
    timeout = (args.scan_seconds + args.capture_seconds + 90) * (args.reconnects + 1) + 30
    root = Path(__file__).resolve().parents[1]
    files = {name: (root / "healthdb" / name).read_text(encoding="utf-8-sig") for name in
             ("__init__.py", "storage.py", "bluetooth_adapter.py", "bangle.py", "bangle_transport.py", "bangle_capture.py")}
    try:
        completed = subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--", "ssh", "-T", "-S", "/tmp/codex-agent-%C",
                                    "-o", "BatchMode=yes", "megan@shackubu.home.arpa", "python3 -c " + shlex.quote(REMOTE)],
                                   input=json.dumps({"files": files, "arguments": arguments, "timeout": timeout}).encode(),
                                   capture_output=True, timeout=timeout + 60)
        summary = json.loads(completed.stdout)
        if (set(summary) != {"status", "details_saved_on_nas"}
                or summary["status"] not in {"preflight_ready", "dependencies_missing", "profile_prepared", "discovery_saved",
                                              "capture_saved", "idle_identified", "capture_failed", "reconnect_limit_reached", "check_failed"}
                or not isinstance(summary["details_saved_on_nas"], bool)):
            raise ValueError("Invalid private checker summary")
        print(json.dumps(summary))
        return completed.returncode
    except Exception:
        # SSH/bootstrap failures also avoid showing raw remote diagnostics.
        print(json.dumps({"status": "check_failed", "details_saved_on_nas": False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
