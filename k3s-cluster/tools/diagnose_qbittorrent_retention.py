"""Read-only state-pair fingerprint diagnosis; creates only a NAS receipt."""
import hashlib
import json
import os
import stat
import sys
import time

p = json.load(sys.stdin)
sys.path.insert(0, "/usr/local/libexec/homelab-downloader")
from service_state import NASStore

results = []
with NASStore(p["nas_root"], "review/infrastructure/qbittorrent/backups") as store:
    names = sorted(name for name in os.listdir(store.fd) if name.startswith("state-"))
    def fingerprints():
        return {name: (info.st_ino, info.st_size, info.st_mtime_ns)
                for name in names for info in [os.stat(name, dir_fd=store.fd, follow_symlinks=False)]}
    for attempt in range(3):
        before = fingerprints()
        tags = []
        for name in names:
            if name.endswith(".json"):
                tags.append(store.read_json(name).get("service"))
            else:
                descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=store.fd)
                with os.fdopen(descriptor, "rb") as stream:
                    assert stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
                    hashlib.file_digest(stream, "sha256")
        store.write_json("retention-probe.json", {"attempt": attempt})
        after = fingerprints()
        changed = {name: {key: [before[name][index], after[name][index]]
                         for index, key in enumerate(("inode", "size", "mtime"))
                         if before[name][index] != after[name][index]}
                   for name in names if before[name] != after[name]}
        results.append({"changed": changed, "service_tags": tags})
        time.sleep(1)
    store.write_json("retention-fingerprint-diagnosis.json", results)
print(json.dumps({"attempts": len(results), "state_files": len(names),
                  "all_tagged": all(tag == "qbittorrent" for result in results for tag in result["service_tags"]),
                  "changed_field_counts": [{key: sum(key in values for values in result["changed"].values())
                                            for key in ("inode", "size", "mtime")} for result in results]}))
