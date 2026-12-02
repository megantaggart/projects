"""Stream this code-only project to NAS and run its CLI on the agent box.

Usage: python tools/agent.py [--verify] init|status|import-json|...
Never pass actual measurement values on the command line. Import files must
already exist on the NAS. No health payload is downloaded or cached locally.
"""

import base64
import hashlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile


REMOTE = r'''
import base64, contextlib, hashlib, io, json, os, pathlib, sys, tarfile, unittest
config = json.loads(base64.b64decode(sys.argv[1]))
root = pathlib.Path('/mnt/nas/Health/health-monitor')
# Validate using the exact source shipped in memory before any NAS write.
namespace = {'__name__': 'storage_bootstrap'}
exec(config['storage_code'], namespace)
assert namespace['data_root']() == root
destination = namespace['require_nas_path'](root / 'code' / config['version'])
destination.mkdir(parents=True, exist_ok=True)
with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as archive:
    for member in archive:
        relative = pathlib.PurePosixPath(member.name)
        assert not relative.is_absolute() and '..' not in relative.parts
        path = namespace['require_nas_path'](destination.joinpath(*relative.parts))
        assert path.is_relative_to(destination) and member.isfile()
        payload = archive.extractfile(member).read()
        assert hashlib.sha256(payload).hexdigest() == config['files'][member.name]
        if path.exists():
            assert path.read_bytes() == payload, 'Code snapshot conflicts'
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as output:
                output.write(payload)
for relative, digest in config['files'].items():
    assert hashlib.sha256((destination / relative).read_bytes()).hexdigest() == digest
sys.dont_write_bytecode = True
sys.path.insert(0, str(destination))
if config['verify']:
    suite = unittest.defaultTestLoader.discover(str(destination / 'tests'))
    log = io.StringIO()
    result = unittest.TextTestRunner(stream=log).run(suite)
    if not result.wasSuccessful():
        print(log.getvalue(), file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps({'tests': result.testsRun, 'skipped': len(result.skipped), 'status': 'passed'}))
from healthdb.__main__ import main
main(config['arguments'])
'''


def main():
    project = Path(__file__).resolve().parents[1]
    arguments = sys.argv[1:]
    verify = bool(arguments and arguments[0] == "--verify")
    if verify:
        arguments = arguments[1:]
    if not arguments:
        arguments = ["status"]
    # Whitelist only code and synthetic fixtures, never arbitrary repo files.
    paths = sorted((project / "healthdb").glob("*.py")) + sorted((project / "tests").glob("*.py"))
    paths += sorted((project / 'devices' / 'bangle2').glob('*.js')) + sorted((project / 'devices' / 'bangle2').glob('*.cjs'))
    paths += sorted((project / 'tools').glob('*.py'))
    paths += [project / "healthdb" / "web" / name for name in ("index.html", "style.css", "app.js")]
    paths += [project / name for name in ("README.md", "DESIGN.md", "AGENTS.md", "examples/laboratory.json")]
    payloads = {path.relative_to(project).as_posix(): path.read_bytes() for path in paths}
    files = {name: hashlib.sha256(payload).hexdigest() for name, payload in payloads.items()}
    version = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:16]
    config = {"files": files, "version": version, "verify": verify, "arguments": arguments,
              "storage_code": payloads["healthdb/storage.py"].decode("utf-8-sig")}
    encoded_config = base64.b64encode(json.dumps(config).encode("utf-8")).decode("ascii")
    command = "python3 -c " + shlex.quote(REMOTE) + " " + encoded_config
    child = subprocess.Popen(
        ["wsl", "-d", "Ubuntu-24.04", "--", "ssh", "-T", "-S", "/tmp/codex-agent-%C",
         "-o", "BatchMode=yes", "megan@agent.home.arpa", command], stdin=subprocess.PIPE,
    )
    try:
        with tarfile.open(fileobj=child.stdin, mode="w|") as archive:
            for name, payload in payloads.items():
                member = tarfile.TarInfo(name)
                member.size = len(payload)
                archive.addfile(member, io.BytesIO(payload))
        child.stdin.close()
        status = child.wait()
    except BaseException:
        child.kill()
        child.wait()
        raise
    raise SystemExit(status)


if __name__ == "__main__":
    main()
