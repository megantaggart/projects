"""Install the reviewed local viewer on one explicitly selected Linux worker.

Private JSON stdin supplies the chosen host/config and kiosk source. The caller
must save before-state and this result on NAS; this tool mounts no NAS, installs
no packages and never reboots or changes cluster/VPN/update/time services.
"""
from __future__ import annotations

import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import socket
import subprocess
import sys
import time
import types


def command(args, *, check=True, timeout=30):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError("Kiosk installation action failed")
    return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}


def write(path, content, mode, uid=0, gid=0):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Refusing a redirected kiosk installation file")
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + ".kiosk-pending")
    descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(descriptor, "w") as output:
        os.fchmod(output.fileno(), mode); os.fchown(output.fileno(), uid, gid)
        output.write(content); output.flush(); os.fsync(output.fileno())
    pending.replace(path)


def main():
    request = json.load(sys.stdin)
    if os.geteuid() != 0 or socket.gethostname() != request["expected_hostname"]:
        raise ValueError("Root and the explicitly selected display host are required")
    module = types.ModuleType("reviewed_kiosk_source")
    exec(compile(request["source"], "kiosk_node.py", "exec"), module.__dict__)
    config = module.validate(request["config"])
    plan = module.render(config)
    if command(["systemctl", "is-active", "display-manager"], check=False)["returncode"] == 0:
        raise ValueError("Review the existing desktop before replacing its local session")
    for path, digest in request["previous_hashes"].items():
        candidate = Path(path)
        current = hashlib.sha256(candidate.read_bytes()).hexdigest() if candidate.is_file() else None
        if candidate.is_symlink() or current != digest:
            raise RuntimeError("Kiosk target changed since its NAS before-state was saved")
    user = config["user"]
    try:
        account = pwd.getpwnam(user)
        if account.pw_uid != config["uid"] or account.pw_dir != "/home/" + user or account.pw_shell != "/usr/sbin/nologin":
            raise ValueError("An existing viewer must match the reviewed locked account")
    except KeyError:
        command(["useradd", "--uid", str(config["uid"]), "--user-group", "--create-home",
                 "--home-dir", "/home/" + user, "--shell", "/usr/sbin/nologin", "--comment", "Local alarm viewer", user])
    command(["passwd", "--lock", user])
    account = pwd.getpwnam(user)
    os.chmod(account.pw_dir, 0o700)
    memberships = {group.gr_name for group in grp.getgrall() if user in group.gr_mem}
    if memberships & {"sudo", "adm", "docker", "lxd", "disk", "root"}:
        raise ValueError("Viewer must not have administrative groups")
    command(["usermod", "--append", "--groups", "render,video", user])
    root = Path("/etc/homelab-kiosk")
    root.mkdir(mode=0o750, exist_ok=True); os.chown(root, 0, account.pw_gid); os.chmod(root, 0o750)
    for path, description in plan["files"].items():
        owner = description["owner"]
        write(path, description["content"], int(description["mode"], 8), 0, account.pw_gid if owner == "root:" + user else 0)
    write("/usr/local/libexec/homelab-kiosk.py", request["source"], 0o755)
    ssh_source = Path("/etc/ssh/sshd_config").read_text()
    if "Include /etc/ssh/sshd_config.d/*.conf" not in ssh_source:
        raise ValueError("Verify sshd includes before enforcing the viewer SSH deny rule")
    write("/etc/ssh/sshd_config.d/90-homelab-kiosk.conf", "# Local display account has no remote login.\nDenyUsers " + user + "\n", 0o644)
    checks = {"sshd": command(["/usr/sbin/sshd", "-t"]),
              "units": command(["systemd-analyze", "verify", "/etc/systemd/system/homelab-kiosk.service", "/etc/systemd/system/homelab-kiosk-firewall.service"]),
              "firewall_syntax": command(["nft", "--check", "-f", "/etc/homelab-kiosk/uid-firewall.nft"])}
    command(["systemctl", "reload", "ssh.service"])
    command(["systemctl", "daemon-reload"])
    # The persistent slice drop-in also covers Snap's separately created scopes.
    # Apply its limits immediately to an already running user manager.
    command(["systemctl", "set-property", "--runtime", "user-" + str(config["uid"]) + ".slice",
             "MemoryHigh=1G", "MemoryMax=2G", "MemorySwapMax=0", "TasksMax=1024"])
    command(["systemctl", "enable", "--now", "homelab-kiosk-firewall.service"])
    command(["systemctl", "enable", "--now", "homelab-kiosk.service"])
    time.sleep(12)
    status = command(["systemctl", "show", "homelab-kiosk.service", "-p", "ActiveState", "-p", "SubState", "-p", "MainPID", "-p", "NRestarts", "-p", "ExecMainStatus"])
    processes = command(["ps", "-u", user, "-o", "pid,ppid,comm,args"])
    result = {"settings": config, "checks": checks, "service_status": status, "viewer_processes": processes,
              "viewer_account": {"uid": account.pw_uid, "gid": account.pw_gid, "shell": account.pw_shell, "password_locked": True, "ssh_denied": True},
              "no_reboot": True, "no_packages_installed_by_this_tool": True}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
