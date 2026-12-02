"""Check a NAS K3s backup by restoring it in an isolated temporary server.

Root JSON stdin: nas_root, backup_relative. Uses backup_k3s.py beside this file.
This is an isolated datastore/bootstrap restore check, not application acceptance.
No live service is stopped; all clone writes are confined to its unique directory.
"""

import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid

from backup_k3s import atomic_write, require_network_fd


PARENT = Path("/var/lib/rancher")
CLEAN_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
RESET_MESSAGE = b"Managed etcd cluster membership has been reset"

WORKER = r'''
import json,os,pathlib,subprocess,sys
def require(value):
 if not value: raise RuntimeError('Isolated restore guard failed')
def invocation(base,binary):
 # The self-extracting launcher runs before YAML parsing. Both inputs must
 # point at the clone before it can acquire a lock or extract its binaries.
 env={'PATH':'/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
      'HOME':str(base),'TMPDIR':str(base/'tmp'),'XDG_CACHE_HOME':str(base/'cache'),
      'LC_ALL':'C','K3S_DATA_DIR':str(base/'data')}
 argv=[binary,'server','--data-dir',str(base/'data'),'--config',str(base/'test-config.json')]
 return argv,env
def verify_node_bind(base,target=pathlib.Path('/etc/rancher/node')):
 require(os.path.samestat((base/'node').stat(),target.stat()))
 require((target/'.restore-check-owned').read_text()==base.name)
def main():
 base=pathlib.Path(sys.argv[1]); binary=sys.argv[2]; ip=sys.argv[3]
 require(pathlib.Path('/proc/self/ns/net').readlink()!=pathlib.Path('/proc/1/ns/net').readlink())
 require(pathlib.Path('/proc/self/ns/mnt').readlink()!=pathlib.Path('/proc/1/ns/mnt').readlink())
 require((base/'.restore-check-owned').read_text()==base.name)
 verify_node_bind(base)
 config=json.loads((base/'test-config.json').read_text())
 require(config['data-dir']==str(base/'data') and config['disable-agent'] is True)
 require(config['write-kubeconfig']==str(base/'kubeconfig'))
 require(config['token-file']==str(base/'server-token') and config['etcd-s3'] is False)
 require(pathlib.Path(config['cluster-reset-restore-path']).parent==base)
 require('server' not in config and 'datastore-endpoint' not in config)
 argv,env=invocation(base,binary)
 for command in ([ip,'link','set','lo','up'],[ip,'addr','add','192.0.2.10/32','dev','lo'],
                 [ip,'route','replace','default','dev','lo']):
  subprocess.run(command,check=True,env=env)
 os.chdir(base)
 os.execve(binary,argv,env)
if __name__=='__main__': main()
'''


def validate_base(base):
    if base.parent != PARENT or not re.fullmatch(r"k3s-restore-check-[0-9a-f]{32}", base.name):
        raise ValueError("Invalid isolated restore directory")


def configuration(base, snapshot):
    validate_base(base)
    if Path(snapshot).name != snapshot or snapshot in {"", ".", ".."} or "\\" in snapshot:
        raise ValueError("Invalid snapshot filename")
    return {"data-dir": str(base / "data"), "token-file": str(base / "server-token"),
        "write-kubeconfig": str(base / "kubeconfig"), "write-kubeconfig-mode": "0600",
        "node-name": "restore-check-" + base.name[-12:], "node-ip": "192.0.2.10",
        "advertise-address": "192.0.2.10", "bind-address": "127.0.0.1",
        "disable-agent": True, "cluster-reset": True,
        "cluster-reset-restore-path": str(base / snapshot), "etcd-s3": False,
        "secrets-encryption": True, "etcd-disable-snapshots": True,
        "disable": ["traefik", "servicelb", "local-storage"]}


def unit_command(base, binary):
    validate_base(base)
    unit = base.name + ".service"
    properties = {"Type": "exec", "PrivateNetwork": "yes", "PrivateTmp": "yes",
        "PrivateDevices": "yes", "ProtectSystem": "strict", "ProtectHome": "yes",
        "ProtectKernelTunables": "yes", "ProtectKernelModules": "yes",
        "ProtectControlGroups": "yes", "NoNewPrivileges": "yes",
        "CapabilityBoundingSet": "~CAP_SYS_ADMIN CAP_SYS_MODULE CAP_SYS_RAWIO",
        # The bootstrap executor needs this fixed node-password location even
        # with the agent disabled. It is an alias of private clone state only;
        # the worker verifies the actual bound inode and marker before K3s runs.
        "BindPaths": str(base / "node") + ":/etc/rancher/node",
        "ReadWritePaths": str(base) + " /etc/rancher/node",
        "InaccessiblePaths": "-/etc/rancher/k3s -/var/lib/rancher/k3s -/run/k3s -/var/lib/kubelet",
        "RuntimeMaxSec": "300", "TimeoutStopSec": "20", "KillMode": "control-group",
        "MemoryMax": "2G", "CPUQuota": "100%", "Nice": "10"}
    return ["systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--unit=" + unit,
        *["--property=" + key + "=" + value for key, value in properties.items()],
        "/usr/bin/python3", "-c", WORKER, str(base), binary,
        shutil.which("ip", path=CLEAN_PATH) or "/usr/sbin/ip"]


def open_backup(root, relative):
    if (not isinstance(relative, str) or not relative or "\\" in relative
            or relative.startswith("/") or any(p in {"", ".", ".."} for p in relative.split("/"))):
        raise ValueError("Backup must be a relative NAS directory")
    Path(root).stat()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require_network_fd(fd)
        for part in relative.split("/"):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            require_network_fd(fd)
        return fd
    except BaseException:
        os.close(fd)
        raise


def verified_copy(fd, name, expected, target):
    if Path(name).name != name or "\\" in name or name in {"", ".", ".."}:
        raise ValueError("Invalid backup artifact filename")
    if not re.fullmatch(r"[0-9a-f]{64}", expected["sha256"]):
        raise ValueError("Invalid artifact checksum")
    require_network_fd(fd)
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
    with os.fdopen(source, "rb") as input_file:
        info = os.fstat(input_file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected["bytes"]:
            raise ValueError("Backup artifact size mismatch")
        target_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        digest = hashlib.sha256()
        with os.fdopen(target_fd, "wb") as output:
            while chunk := input_file.read(1024 * 1024):
                digest.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if digest.hexdigest() != expected["sha256"]:
            raise ValueError("Backup artifact checksum mismatch")


def restore_evidence(base, result):
    required = [base / "data/server/db/reset-flag", base / "data/server/db/etcd/member/snap/db",
                base / "data/server/tls/server-ca.crt", base / "data/server/tls/server-ca.key"]
    return (result.returncode == 0 and RESET_MESSAGE in result.stdout + result.stderr
            and all(p.is_file() for p in required) and required[1].stat().st_size > 0)


def stage_server_tokens(fd, expected, base):
    # Restore's early bootstrap reads this conventional data-dir path before
    # the configured token-file is fully applied. Verify the NAS bytes for both.
    for directory in (base / "data", base / "data/server"):
        directory.mkdir(mode=0o700)
    for target in (base / "server-token", base / "data/server/token"):
        verified_copy(fd, "server-token", expected, target)


def main():
    base = fd = None
    owned = False
    launched = False
    stopped = True
    record = {"status": "restore_check_failed", "scope": "isolated_snapshot_and_bootstrap_restore",
              "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        if os.name != "posix" or os.geteuid() != 0:
            raise RuntimeError("Run on Linux as root")
        settings = json.load(sys.stdin)
        fd = open_backup(settings["nas_root"], settings["backup_relative"])
        manifest_fd = os.open("manifest.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        with os.fdopen(manifest_fd, "r") as input_file:
            manifest = json.load(input_file)
        if manifest["status"] != "backup_complete":
            raise ValueError("Backup has no completed manifest")
        run_id = uuid.uuid4().hex
        base = PARENT / ("k3s-restore-check-" + run_id)
        validate_base(base)
        base.mkdir(mode=0o700)
        (base / ".restore-check-owned").write_text(base.name)
        owned = True
        for name in ("tmp", "cache", "node"):
            (base / name).mkdir(mode=0o700)
        (base / "node/.restore-check-owned").write_text(base.name)
        snapshot = manifest["snapshot"]["name"]
        config = configuration(base, snapshot)
        verified_copy(fd, snapshot, manifest["snapshot"], base / snapshot)
        stage_server_tokens(fd, manifest["server_token"], base)
        config_path = base / "test-config.json"
        config_path.write_text(json.dumps(config))
        config_path.chmod(0o600)
        binary = settings.get("k3s_binary", "/usr/local/bin/k3s")
        if not Path(binary).is_absolute():
            raise ValueError("K3s executable must be absolute")
        launched, stopped = True, False
        result = subprocess.run(unit_command(base, binary), capture_output=True, timeout=340,
                                env={"PATH": CLEAN_PATH, "LC_ALL": "C"})
        record.update(code=result.returncode, stdout=result.stdout.decode(errors="replace"),
                      stderr=result.stderr.decode(errors="replace"),
                      verified_snapshot_hash=manifest["snapshot"]["sha256"])
        if restore_evidence(base, result):
            record["status"] = "isolated_restore_check_passed"
    except Exception as error:
        record["error_type"] = type(error).__name__
    finally:
        if launched:
            try:
                subprocess.run(["systemctl", "stop", base.name + ".service"],
                               capture_output=True, timeout=40)
                state = subprocess.run(["systemctl", "show", base.name + ".service",
                    "-p", "ActiveState", "-p", "MainPID"], capture_output=True, text=True, timeout=10)
                stopped = "MainPID=0" in state.stdout and any(
                    "ActiveState=" + value in state.stdout for value in ("inactive", "failed"))
            except Exception:
                stopped = False
        record["isolated_unit_stopped"] = stopped
        if not stopped:
            record["status"] = "restore_check_failed"
        if owned and stopped:
            validate_base(base)
            try:
                if not base.is_symlink() and (base / ".restore-check-owned").read_text() == base.name:
                    shutil.rmtree(base)
                    record["runtime_cleanup"] = "completed"
                else:
                    record["runtime_cleanup"] = "ownership_check_failed"
                    record["status"] = "restore_check_failed"
            except OSError:
                record["runtime_cleanup"] = "failed"
                record["status"] = "restore_check_failed"
        if fd is not None:
            try:
                name = "restore-check-" + (base.name[-32:] if base else uuid.uuid4().hex) + ".json"
                atomic_write(fd, name, [json.dumps(record, indent=2).encode()])
            except Exception:
                record["status"] = "restore_check_failed"
            os.close(fd)
        print(json.dumps({"status": record["status"]}))
    return 0 if record["status"] == "isolated_restore_check_passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
