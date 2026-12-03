"""Complete the reviewed downloader backup install after a source-only fix."""
import json
import os
from pathlib import Path
import subprocess
import sys

request = json.load(sys.stdin)
source = request["sources"]["qbittorrent_state.py"]
compile(source, "qbittorrent_state.py", "exec")
configuration = json.loads(Path("/etc/homelab-services/qbittorrent-backup.json").read_text())
assert configuration["owner_generation"] == "docker-source-1"
names = configuration["source_containers"]

def running():
    result = subprocess.run(["docker", "inspect", "--format", "{{.Id}} {{.State.Running}}", *names],
                            capture_output=True, text=True, check=True, timeout=20)
    records = [line.split() for line in result.stdout.splitlines()]
    assert len(records) == 2 and all(record[1] == "true" for record in records)
    return [record[0] for record in records]

before = running()
target = Path("/usr/local/libexec/homelab-downloader/qbittorrent_state.py")
descriptor = os.open(target, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
with os.fdopen(descriptor, "w") as output:
    output.write(source); output.flush(); os.fsync(output.fileno())
for command in (["systemctl", "reset-failed", "homelab-qbittorrent-backup.service"],
                ["systemctl", "start", "homelab-qbittorrent-backup.service"],
                ["systemctl", "enable", "--now", "homelab-qbittorrent-backup.timer"]):
    subprocess.run(command, capture_output=True, text=True, check=True, timeout=195)
assert running() == before
receipt = json.loads(Path("/run/homelab-services/qbittorrent-backup.json").read_text())
assert receipt["healthy"]
print(json.dumps({**receipt, "timer_active": subprocess.run(
    ["systemctl", "is-active", "--quiet", "homelab-qbittorrent-backup.timer"]).returncode == 0,
    "source_containers_unchanged": True}))
