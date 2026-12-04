"""Code-only SSH wrapper for bounded Bangle checks on the prepared radio host.

Default is an idle NAS preflight, not discovery, pairing or installation.
Identifiers, raw replies and review files never return to this machine.
"""

import argparse
import json
from pathlib import Path
import subprocess

try:
    from .bangle_remote import DEFAULT_HOST, run_remote, valid_host
except ImportError:
    from bangle_remote import DEFAULT_HOST, run_remote, valid_host


def bounded_capture_seconds(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError('capture-seconds must be an integer between 1 and 1200') from None
    if not 1 <= number <= 1200:
        raise argparse.ArgumentTypeError('capture-seconds must be between 1 and 1200')
    return number



def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=valid_host, default=DEFAULT_HOST)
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
             ("__init__.py", "storage.py", "gateway_paths.py", "bluetooth_adapter.py", "bangle.py", "bangle_transport.py", "bangle_capture.py", "bangle_agent.py")}
    try:
        return run_remote({"files": files, "arguments": arguments, "timeout": timeout},
                          "check", args.host, timeout + 60)
    except Exception:
        # SSH/bootstrap failures also avoid showing raw remote diagnostics.
        print(json.dumps({"status": "check_failed", "details_saved_on_nas": False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
