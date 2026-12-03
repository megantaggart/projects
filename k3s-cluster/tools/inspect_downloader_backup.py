"""Diagnose state-backup execution without changing the downloader or VPN."""
import json
from pathlib import Path
import subprocess
import sys
import traceback

sys.path.insert(0, "/usr/local/libexec/homelab-downloader")
import qbittorrent_state

result = {}
try:
    result["previous_receipt"] = json.loads(Path("/run/homelab-services/qbittorrent-backup.json").read_text())
except OSError as error:
    result["receipt_error_type"] = type(error).__name__
settings = json.loads(Path("/etc/homelab-services/qbittorrent-backup.json").read_text())
try:
    result["unsandboxed_snapshot"] = qbittorrent_state.snapshot(settings)
except Exception as error:
    result["error_type"] = type(error).__name__
    result["frames"] = [{"line": frame.lineno, "function": frame.name}
                        for frame in traceback.extract_tb(error.__traceback__)]
result["unit"] = subprocess.run(["systemctl", "show", "homelab-qbittorrent-backup.service",
                              "-p", "Result", "-p", "ExecMainStatus"],
                              capture_output=True, text=True).stdout.splitlines()
print(json.dumps(result))
