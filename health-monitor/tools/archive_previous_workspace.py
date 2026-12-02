"""One-off: stream the previous checkout to NAS and verify every file.

No payload is staged locally and this script never deletes the source. Run the
local removal separately only after this command reports verified success.
"""

import hashlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import tarfile


SOURCE = Path(r"C:\github\projects\healthDBrd")
DESTINATION = "/mnt/nas/Health/Archive/previous-local-workspace-2026-12-01"

REMOTE = r'''
import hashlib, json, pathlib, shutil, subprocess, sys, tarfile
root = pathlib.Path('/mnt/nas/Health')
mount = json.loads(subprocess.check_output(['findmnt','--json','-T',str(root),'-o','TARGET,SOURCE,FSTYPE'],text=True))
def rows(items):
    for row in items:
        yield row
        yield from rows(row.get('children',[]))
assert any(row.get('fstype') in ('cifs','smb3') and row.get('source') in ('//10.10.10.130/public','//tnas.home.arpa/public') for row in rows(mount['filesystems'])), 'Expected NAS unavailable'
assert root.resolve() == root and root.is_dir(), 'Unexpected NAS root'
destination = pathlib.Path(sys.argv[1])
assert destination.resolve().is_relative_to(root / 'Archive'), 'Archive path escapes NAS'
assert not destination.exists(), 'Archive already exists; inspect before resuming'
destination.mkdir()
with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as archive:
    for member in archive:
        relative = pathlib.PurePosixPath(member.name)
        assert not relative.is_absolute() and '..' not in relative.parts, 'Unsafe archive path'
        target = destination.joinpath(*relative.parts)
        assert target.resolve().is_relative_to(destination), 'Archive path escape'
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        elif member.isfile():
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open('xb') as output:
                shutil.copyfileobj(source, output)
        else:
            raise ValueError('Only regular files/directories are allowed')
manifest = json.loads((destination / 'manifest.json').read_text())
for relative, expected in manifest['files'].items():
    path = destination / 'workspace' / relative
    with path.open('rb') as handle:
        actual = hashlib.file_digest(handle, 'sha256').hexdigest()
    assert actual == expected, 'Archive verification failed'
actual_files = {path.relative_to(destination / 'workspace').as_posix() for path in (destination / 'workspace').rglob('*') if path.is_file()}
assert actual_files == set(manifest['files']), 'Archive file set differs'
receipt = {'status':'verified', 'files':len(actual_files), 'bytes':manifest['bytes'], 'archive':str(destination)}
(destination / 'verification.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt))
'''


def main():
    source = SOURCE.resolve(strict=True)
    if source != Path(r"C:\github\projects\healthDBrd") or source.is_symlink():
        raise ValueError("Unexpected previous workspace path")
    files = {}
    total = 0
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not path.resolve().is_relative_to(source):
            raise ValueError("Source contains a symlink or escaping path")
        if path.is_file():
            with path.open("rb") as handle:
                files[path.relative_to(source).as_posix()] = hashlib.file_digest(handle, "sha256").hexdigest()
            total += path.stat().st_size
    manifest = {"files": files, "bytes": total}
    command = "python3 -c " + shlex.quote(REMOTE) + " " + shlex.quote(DESTINATION)
    child = subprocess.Popen(
        ["wsl", "-d", "Ubuntu-24.04", "--", "ssh", "-T", "-S", "/tmp/codex-agent-%C",
         "-o", "BatchMode=yes", "megan@agent.home.arpa", command],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        with tarfile.open(fileobj=child.stdin, mode="w|") as archive:
            archive.add(source, arcname="workspace", recursive=True)
            payload = json.dumps(manifest).encode("utf-8")
            member = tarfile.TarInfo("manifest.json")
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
        child.stdin.close()
        child.stdin = None
        stdout, stderr = child.communicate()
    except BaseException:
        child.kill()
        child.communicate()
        raise
    if child.returncode:
        raise RuntimeError("NAS archive failed; local source retained. " + stderr.decode("utf-8", errors="replace"))
    receipt = json.loads(stdout)
    if receipt.get("status") != "verified" or receipt.get("files") != len(files):
        raise ValueError("NAS verification receipt mismatch; local source retained")
    # Ensure the source did not change while it was being transferred.
    for relative, expected in files.items():
        with (source / relative).open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                raise ValueError("Source changed during archive; retain it for review")
    current = {path.relative_to(source).as_posix() for path in source.rglob("*") if path.is_file()}
    if current != set(files):
        raise ValueError("Source file set changed; retain it for review")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
