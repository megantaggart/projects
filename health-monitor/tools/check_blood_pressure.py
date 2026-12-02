"""Send code only for bounded UA-651BLE arrival checks; diagnostics stay on NAS.

Default: read-only preflight, without scanning or connecting. Explicit options
prepare a NAS profile, scan, or capture from the physically confirmed profile.
This tool never installs services or changes controller modes.
"""

import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess


REMOTE = r'''
import hashlib, json, os, pathlib, subprocess, sys
payload = json.load(sys.stdin)
namespace = {'__name__': 'nas_storage_bootstrap'}
exec(payload['files']['storage.py'], namespace)
root = namespace['data_root']()
guard = namespace['require_nas_path']
identity = hashlib.sha256(json.dumps(payload['files'], sort_keys=True).encode()).hexdigest()[:16]
code_root = guard(root / 'devices' / 'blood-pressure' / 'code' / identity)
package = guard(code_root / 'healthdb')
package.mkdir(parents=True, exist_ok=True)
for name, source in payload['files'].items():
    assert name in ('__init__.py', 'storage.py', 'bluetooth_adapter.py', 'blood_pressure.py', 'blood_pressure_capture.py')
    destination = guard(package / name)
    if destination.exists():
        assert destination.read_text(encoding='utf-8') == source
    else:
        with destination.open('x', encoding='utf-8') as output:
            output.write(source)
arguments = payload['arguments']
allowed = {'--prepare-profile', '--discover', '--capture', '--pair', '--scan-seconds', '--capture-seconds'}
assert all(value in allowed or (value.isdigit() and 1 <= int(value) <= 120) for value in arguments)
environment = dict(os.environ, PYTHONPATH=str(code_root), PYTHONDONTWRITEBYTECODE='1')
command = ['/home/megan/projects/health-monitor-reader/.venv/bin/python', '-m', 'healthdb.blood_pressure_capture', *arguments]
result = subprocess.run(command, env=environment, capture_output=True, timeout=350)
logs = guard(root / 'devices' / 'blood-pressure')
logs.mkdir(parents=True, exist_ok=True)
guard(logs / 'last-check.stderr.log').write_bytes(result.stderr)
try:
    summary = json.loads(result.stdout)
    assert set(summary) == {'status', 'details_saved_on_nas'}
    assert summary['status'] in {'preflight_ready', 'dependencies_missing', 'profile_prepared', 'discovery_saved',
                                  'capture_saved', 'capture_failed', 'no_measurement_received', 'check_failed'}
    assert isinstance(summary['details_saved_on_nas'], bool)
except Exception:
    guard(logs / 'last-check.stdout.log').write_bytes(result.stdout)
    summary = {'status': 'check_failed', 'details_saved_on_nas': True}
print(json.dumps(summary))
raise SystemExit(result.returncode)
'''


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prepare-profile", action="store_true")
    group.add_argument("--discover", action="store_true")
    group.add_argument("--capture", action="store_true")
    parser.add_argument("--pair", action="store_true")
    parser.add_argument("--scan-seconds", type=int, default=60, choices=range(1, 121), metavar="1..120")
    parser.add_argument("--capture-seconds", type=int, default=45, choices=range(1, 121), metavar="1..120")
    args = parser.parse_args(argv)
    if args.pair and not args.capture:
        parser.error("--pair requires --capture")
    arguments = ["--scan-seconds", str(args.scan_seconds), "--capture-seconds", str(args.capture_seconds)]
    for field, option in (("prepare_profile", "--prepare-profile"), ("discover", "--discover"), ("capture", "--capture"), ("pair", "--pair")):
        if getattr(args, field):
            arguments.append(option)
    project = Path(__file__).resolve().parents[1]
    names = ("__init__.py", "storage.py", "bluetooth_adapter.py", "blood_pressure.py", "blood_pressure_capture.py")
    files = {name: (project / "healthdb" / name).read_text(encoding="utf-8-sig") for name in names}
    # Arguments contain only bounded durations and modes, never addresses/values.
    result = subprocess.run(["wsl", "-d", "Ubuntu-24.04", "--", "ssh", "-T", "-S", "/tmp/codex-agent-%C",
                             "-o", "BatchMode=yes", "megan@shackubu.home.arpa", "python3 -c " + shlex.quote(REMOTE)],
                            input=json.dumps({"files": files, "arguments": arguments}).encode(), timeout=380)
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
