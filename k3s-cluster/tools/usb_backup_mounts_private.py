"""Bootstrap only the inspected NAS backup mounts and root credential reference.

The controller runs in a zero-swap protected context. Credential-bearing SSH
responses stay in memory and are never archived or printed. Root invokes this
controller explicitly; importing it performs no host operation.
"""
import base64
import ctypes
import hmac
import json
import os
from pathlib import Path
import re
import resource
import shlex
import socket
import stat
import subprocess
import sys
import types
import uuid


HOSTS = {"k3s-cp-01.home.arpa", "k3s-worker-01.home.arpa"}
SOURCE_HOST = "k3s-cp-01.home.arpa"
NAS_ROOT = "/mnt/nas/Health/health-monitor"
EVIDENCE = "review/infrastructure/nas-backup"
CREDENTIAL = "/etc/homelab-usb-backup/nas-credentials"
CORE_CONFIG = "/etc/sysctl.d/90-homelab-backup-no-coredump.conf"
CORE_VALUE = "|/bin/false"
MOUNTS = (("/mnt/nas-backup-source", "source", True),
          ("/mnt/nas-backup-evidence", "evidence_source", False))
NAS_MODULES = ("service_migration_backup", "backup_k3s", "service_state")


def load_nas_modules(sources):
    """Inject reviewed public helpers in memory; no package installation needed."""
    if set(sources) != set(NAS_MODULES) or any(not isinstance(sources[name], str) for name in NAS_MODULES):
        raise ValueError("nas_helper_sources_missing")
    for name in NAS_MODULES:
        module = types.ModuleType(name)
        sys.modules[name] = module
        exec(compile(sources[name], "<public-" + name + ">", "exec"), module.__dict__)


def protect():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(4, 0, 0, 0, 0) or libc.prctl(3, 0, 0, 0, 0):
        raise RuntimeError("process_protection_failed")
    relative = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                    if line.startswith("0::"))
    group = Path("/sys/fs/cgroup") / relative.lstrip("/")
    if ((group / "memory.swap.max").read_text().strip() != "0"
            or (group / "memory.swap.current").read_text().strip() != "0"):
        raise RuntimeError("process_swap_not_disabled")


def validate_plan(plan):
    for key in ("source", "evidence_source"):
        value = plan[key]
        if (not isinstance(value, str) or "@" in value or not re.fullmatch(
                r"//[A-Za-z0-9_.-]+/[A-Za-z0-9_. -]+(?:/[A-Za-z0-9_. -]+)*", value)
                or any(part in {".", ".."} for part in value[2:].split("/"))):
            raise ValueError("invalid_nas_source")
    if plan["evidence_source"] != plan["source"] + "/Health/health-monitor/" + EVIDENCE:
        raise ValueError("evidence_scope_changed")
    reference = plan["credential_reference"]
    if (not isinstance(reference, str) or not reference.startswith("/")
            or any(c.isspace() or c in "\\,%\x00" for c in reference)
            or str(Path(reference)) != reference or ".." in Path(reference).parts):
        raise ValueError("invalid_bootstrap_reference")
    security = plan["security_options"]
    if not isinstance(security, dict) or not set(security) <= {"vers", "sec"}:
        raise ValueError("invalid_security_options")
    for value in security.values():
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", value) or value.lower() == "none":
            raise ValueError("invalid_security_options")
    return plan


def mount_options(helper, plan, reference, readonly):
    validate_plan(plan)
    declared = ",".join(key + "=" + value for key, value in plan["security_options"].items())
    flags = helper.strict_options(Path(reference), 1000, 1000, declared, declared).split(",")
    flags[0] = "ro" if readonly else "rw"
    return ",".join([*flags, "_netdev", "nofail"])


def units(helper, plan, reference):
    result = {}
    for target, key, readonly in MOUNTS:
        bodies = helper.render_units(target, plan[key], mount_options(helper, plan, reference, readonly))
        for suffix, body in zip(("mount", "automount"), bodies):
            name = helper.run(["systemd-escape", "--path", "--suffix=" + suffix, target])
            if not re.fullmatch(r"[A-Za-z0-9_.\\-]+\." + suffix, name):
                raise ValueError("invalid_mount_unit_name")
            result["/etc/systemd/system/" + name] = body
    return result


def atomic_private(path, value, *, private=True):
    """No overwrite: an existing private identical file is a resumable result."""
    path = Path(path)
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError("redirected_private_directory")
    parent = path.parent.stat()
    if parent.st_uid != 0 or stat.S_IMODE(parent.st_mode) & 0o022:
        raise ValueError("unsafe_private_directory")
    if path.exists() or path.is_symlink():
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                    or (stat.S_IMODE(info.st_mode) != 0o600 if private else stat.S_IMODE(info.st_mode) & 0o022)
                    or info.st_size != len(value) or not hmac.compare_digest(stream.read(len(value) + 1), value)):
                raise ValueError("existing_private_file_differs")
        return False
    temporary = path.with_name(".usb-bootstrap-" + uuid.uuid4().hex)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchown(stream.fileno(), 0, 0); os.fchmod(stream.fileno(), 0o600)
            stream.write(value); stream.flush(); os.fsync(stream.fileno())
        os.link(temporary, path, follow_symlinks=False)
        parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try: os.fsync(parent_fd)
        finally: os.close(parent_fd)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def discover(helper):
    from service_state import NASStore
    with NASStore(NAS_ROOT, "review/infrastructure/vpn/k3s-cp-01") as store:
        names = sorted(name for name in os.listdir(store.fd)
                       if re.fullmatch(r"usb-backup-redacted-source-inventory-[0-9]{8}T[0-9]{6}Z\.json", name))
        if not names:
            raise ValueError("source_inventory_missing")
        inventory = store.read_json(names[-1])
    if inventory.get("full_nas_root_network_mount") is not True:
        raise ValueError("full_source_not_inspected")
    inspected = [row for row in inventory["mounts"] if row["target"] == "/mnt/nas" and row["fstype"] == "cifs"]
    reference = inventory["bootstrap_references"]["/mnt/nas"]
    if len(inspected) != 1 or reference.get("protected") is not True:
        raise ValueError("source_inventory_ambiguous")
    actual = helper.find_mount("/mnt/nas")
    if actual.get("target") != "/mnt/nas" or actual.get("fstype") != "cifs":
        raise ValueError("full_source_mount_changed")
    saved = {**actual, "source": inspected[0]["source"]}
    if helper.remote_root(actual) != helper.remote_root(saved):
        raise ValueError("source_mount_changed")
    parent_unit = helper.run(["systemd-escape", "--path", "--suffix=mount", "/mnt/nas"])
    try: declared = helper.run(["systemctl", "show", parent_unit, "--property=Options", "--value"])
    except helper.MountRefused: declared = ""
    if "credentials" not in helper.options(declared):
        declared = helper.fstab_options(Path("/etc/fstab").read_text(), "/mnt/nas")
    # Neither the raw declaration nor the complete kernel options ever leave memory.
    credential = helper.credential_reference(declared)
    if str(credential) != reference["file"]:
        raise ValueError("bootstrap_reference_changed")
    helper.protected_reference(credential, 1000)
    live = helper.options(actual["options"])
    if "guest" in live or live.get("sec") == "none":
        raise ValueError("guest_source_refused")
    security = {key: live[key] for key in ("vers", "sec") if live.get(key) is not None}
    return validate_plan({"source": helper.remote_root(actual), "credential_reference": str(credential),
                          "evidence_source": helper.remote_directory(actual, Path(NAS_ROOT) / EVIDENCE),
                          "security_options": security})


def verify_mount(helper, target, source, readonly):
    actual = helper.find_mount(target)
    flags = helper.options(actual["options"])
    info = Path(target).stat()
    required = {"ro" if readonly else "rw", "nounix", "forceuid", "forcegid", "nosuid", "nodev", "noexec"}
    if (actual.get("target") != target or helper.remote_root(actual) != source or not required <= set(flags)
            or "noperm" in flags or ("rw" if readonly else "ro") in flags
            or flags.get("uid") != "1000" or flags.get("gid") != "1000"
            or int(flags.get("file_mode", "0"), 8) != 0o600 or int(flags.get("dir_mode", "0"), 8) != 0o700
            or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (1000, 1000, 0o700)
            or bool(os.statvfs(target).f_flag & os.ST_RDONLY) != readonly):
        raise ValueError("nas_backup_mount_verification_failed")


def worker(request):
    protect()
    if os.geteuid() != 0:
        raise ValueError("root_required")
    helper = types.ModuleType("credential_nas_mount")
    exec(request["mount_helper"], helper.__dict__)
    action = request["action"]
    actual_host = socket.gethostname().split(".")[0] + ".home.arpa"
    if actual_host not in HOSTS or action in {"discover", "export"} and actual_host != SOURCE_HOST:
        raise ValueError("unexpected_bootstrap_host")
    if action == "discover":
        return discover(helper)
    if action == "inspect":
        return {"core_pattern_before": Path("/proc/sys/kernel/core_pattern").read_text().strip(),
                "unit_metadata": [{"path": name, "exists": Path(name).exists(), "symlink": Path(name).is_symlink()}
                                  for name in units(helper, request["plan"], request["reference"])],
                "source_target": MOUNTS[0][0], "evidence_target": MOUNTS[1][0]}
    if action == "privacy":
        before = Path("/proc/sys/kernel/core_pattern").read_text().strip()
        if before not in {request["expected_before_pattern"], CORE_VALUE}:
            raise ValueError("core_pattern_changed")
        atomic_private(CORE_CONFIG, b"kernel.core_pattern=|/bin/false\n", private=False)
        Path("/proc/sys/kernel/core_pattern").write_text(CORE_VALUE + "\n")
        if Path("/proc/sys/kernel/core_pattern").read_text().strip() != CORE_VALUE:
            raise ValueError("core_output_protection_failed")
        return {"core_output_disabled": True, "core_output_disable_persistent": True}
    if Path("/proc/sys/kernel/core_pattern").read_text().strip() != CORE_VALUE:
        raise ValueError("core_output_not_disabled")
    plan = validate_plan(request["plan"])
    if action == "export":
        if discover(helper) != plan:
            raise ValueError("bootstrap_source_changed")
        descriptor = os.open(plan["credential_reference"], os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in {0, 1000}
                    or stat.S_IMODE(info.st_mode) & 0o077 or not 0 < info.st_size <= 65536):
                raise ValueError("bootstrap_file_not_private")
            value = stream.read(65537)
        if len(value) > 65536 or not value.strip() or b"\x00" in value:
            raise ValueError("bootstrap_file_invalid")
        return {"credential_b64": base64.b64encode(value).decode("ascii")}
    if action != "apply":
        raise ValueError("invalid_action")
    if request["target_host"] != actual_host:
        raise ValueError("unexpected_bootstrap_host")
    copied = False
    if request["target_host"] == SOURCE_HOST:
        if discover(helper) != plan or "credential_b64" in request:
            raise ValueError("bootstrap_source_changed")
        reference = plan["credential_reference"]
    else:
        reference = CREDENTIAL
        parent = Path(CREDENTIAL).parent
        parent.mkdir(mode=0o700, exist_ok=True)
        value = base64.b64decode(request["credential_b64"], validate=True)
        if not 0 < len(value) <= 65536 or b"\x00" in value:
            raise ValueError("bootstrap_file_invalid")
        copied = atomic_private(reference, value)
        del value
    helper.protected_reference(Path(reference), 1000)
    rendered = units(helper, plan, reference)
    for target, _, _ in MOUNTS:
        folder = Path(target)
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.resolve(strict=True) != folder or not folder.is_dir():
            raise ValueError("redirected_mount_target")
        actual = helper.find_mount(target)
        if actual.get("target") != target and any(folder.iterdir()):
            raise ValueError("mount_target_not_empty")
    for name, body in rendered.items():
        atomic_private(name, body.encode())
    helper.run(["systemd-analyze", "verify", *rendered])
    helper.run(["systemctl", "daemon-reload"])
    automounts = [Path(name).name for name in rendered if name.endswith(".automount")]
    helper.run(["systemctl", "enable", "--now", *automounts])
    for target, key, readonly in MOUNTS:
        Path(target).stat()
        helper.run(["systemctl", "start", helper.run(["systemd-escape", "--path", "--suffix=mount", target])])
        verify_mount(helper, target, plan[key], readonly)
    return {"source_mount_verified": True, "source_readonly": True, "evidence_mount_verified": True,
            "evidence_scope_restricted": True, "persistent_automounts": True,
            "worker_bootstrap_file_created": copied, "credential_values_recorded": False,
            "core_output_disabled": True}


LOADER = r'''
import ctypes,json,pathlib,resource,sys
resource.setrlimit(resource.RLIMIT_CORE,(0,0));libc=ctypes.CDLL(None)
assert libc.prctl(4,0,0,0,0)==0 and libc.prctl(3,0,0,0,0)==0
relative=next(v.split(':',2)[2] for v in pathlib.Path('/proc/self/cgroup').read_text().splitlines() if v.startswith('0::'))
group=pathlib.Path('/sys/fs/cgroup')/relative.lstrip('/')
assert (group/'memory.swap.max').read_text().strip()=='0' and (group/'memory.swap.current').read_text().strip()=='0'
sys.path.insert(0,'/usr/local/libexec/homelab-downloader')
try:
 p=json.load(sys.stdin);ns={'__name__':'usb_backup_mounts_worker'};exec(p.pop('module'),ns)
 ns['load_nas_modules'](p.pop('nas_modules'))
 print(json.dumps(ns['worker'](p)))
except BaseException:
 print(json.dumps({'accepted':False,'error_code':'nas_mount_bootstrap_refused'}));raise SystemExit(1)
'''


AUTH_WRAPPER = r'''
import ctypes,os,resource,subprocess,sys
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
libc=ctypes.CDLL(None)
if libc.prctl(4,0,0,0,0) or libc.prctl(3,0,0,0,0):raise SystemExit(71)
# Never buffered-read ahead: the remaining FD0 belongs only to the protected unit.
password=bytearray()
while True:
 char=os.read(0,1)
 if char==b'\n':break
 if not char or len(password)>=65536 or char==b'\x00':raise SystemExit(71)
 password.extend(char)
probe=subprocess.run(['sudo','-n','true'],capture_output=True,timeout=10)
if probe.returncode:
 auth=subprocess.run(['sudo','-S','-p','','-v'],input=bytes(password)+b'\n',capture_output=True,timeout=30)
 if auth.returncode:raise SystemExit(72)
password.clear()
# Keep the authenticator parent alive for sudo's parent-scoped timestamp ticket.
# stdin/stdout are inherited; this process never reads/parses the NAS payload.
raise SystemExit(subprocess.call(COMMAND_LITERAL))
'''


def private_ssh(host, payload, *, password=None):
    if host not in HOSTS:
        raise ValueError("unexpected_bootstrap_host")
    remote = ["sudo", "-n", "systemd-run", "--pipe", "--quiet", "--wait", "--collect",
              "--unit=nas-backup-bootstrap-" + uuid.uuid4().hex[:12], "--property=MemorySwapMax=0",
              "--property=MemoryMax=256M", "--property=LimitCORE=0", "--property=RuntimeMaxSec=180s",
              "python3", "-B", "-c", LOADER]
    if password is not None:
        if host == SOURCE_HOST:
            raise ValueError("source_host_does_not_need_sudo_password")
        if not isinstance(password, str) or any(char in password for char in "\r\n\x00") or len(password.encode()) > 65536:
            raise ValueError("invalid_sudo_input")
        launcher = AUTH_WRAPPER.replace("COMMAND_LITERAL", repr(remote))
        remote = ["python3", "-B", "-c", launcher]
    command = ["ssh", "-4", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ControlMaster=no",
               "-o", "ControlPath=none", "megan@" + host, shlex.join(remote)]
    incoming = ((password + "\n") if password is not None else "") + json.dumps(payload)
    result = subprocess.run(command, input=incoming, capture_output=True, text=True, timeout=240)
    if result.returncode or len(result.stdout) > 262144:
        raise RuntimeError("nas_mount_bootstrap_failed")
    return json.loads(result.stdout)


def main():
    protect()  # before the private request or any credential-bearing response
    from private_admin_input import read_request
    import rollout_host_vpn as transport
    request = read_request()
    host = request["host"]
    if host not in HOSTS:
        raise ValueError("unexpected_bootstrap_host")
    tools = Path(__file__).parent
    payload = {"module": Path(__file__).read_text(),
               "mount_helper": (tools / "credential_nas_mount.py").read_text(),
               "nas_modules": {name: (tools / (name + ".py")).read_text() for name in NAS_MODULES}}
    def invoke(target, body):
        return private_ssh(target, body, password=request.get("ssh_password") if target == host and target != SOURCE_HOST else None)
    plan = invoke(SOURCE_HOST, {**payload, "action": "discover"})
    reference = plan["credential_reference"] if host == SOURCE_HOST else CREDENTIAL
    before = invoke(host, {**payload, "action": "inspect", "plan": plan, "reference": reference})
    transport.archive(host, "usb-backup-mounts-before", {"plan": plan, "before": before})
    transport.ssh_python("agent.home.arpa", r'''
import json,sys,types
p=json.load(sys.stdin)
for name in ('service_migration_backup','backup_k3s','service_state'):
 module=types.ModuleType(name);sys.modules[name]=module;exec(p['nas_modules'][name],module.__dict__)
from service_state import NASStore
with NASStore('/mnt/nas/Health/health-monitor','review/infrastructure/nas-backup') as store:
 store.write_json('mount-bootstrap-before-'+p['host']+'.json',p['metadata'])
print(json.dumps({'evidence_directory_ready':True}))
''', {"host": host.split(".")[0], "metadata": {"plan": plan, "before": before}, "nas_modules": payload["nas_modules"]})
    privacy = invoke(host, {**payload, "action": "privacy", "expected_before_pattern": before["core_pattern_before"]})
    if host != SOURCE_HOST:
        source_before = invoke(SOURCE_HOST, {**payload, "action": "inspect", "plan": plan,
                                                 "reference": plan["credential_reference"]})
        transport.archive(SOURCE_HOST, "usb-backup-mounts-before-credential-export", source_before)
        invoke(SOURCE_HOST, {**payload, "action": "privacy", "expected_before_pattern": source_before["core_pattern_before"]})
        secret = invoke(SOURCE_HOST, {**payload, "action": "export", "plan": plan})
    else:
        secret = {}
    # Never send `secret`, its SSH result or the complete request to an archive.
    result = invoke(host, {**payload, "action": "apply", "target_host": host, "plan": plan, **secret})
    secret.clear()
    transport.archive(host, "usb-backup-mounts-accepted", {"acceptance": result, "privacy": privacy})
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
