"""Temporary Firefox/Marionette acceptance, with no persistent debug listener.

Run as root on the installed kiosk host. A separate private/headless profile is
created for the dedicated viewer, tested over loopback, and removed in finally.
Only booleans/status are returned; page contents and credentials are not read.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid


class Marionette:
    def __init__(self, stream):
        self.stream = stream
        self.identifier = 0
        hello = self.read()
        if hello.get("applicationType") != "gecko" or hello.get("marionetteProtocol") != 3:
            raise RuntimeError("Unexpected local browser protocol")

    def read(self):
        prefix = bytearray()
        while True:
            value = self.stream.recv(1)
            if not value:
                raise RuntimeError("Browser protocol closed")
            if value == b":":
                break
            if not value.isdigit() or len(prefix) >= 9:
                raise RuntimeError("Invalid browser frame length")
            prefix.extend(value)
        size = int(prefix)
        if not 0 < size <= 1024 * 1024:
            raise RuntimeError("Oversized browser protocol frame")
        body = bytearray()
        while len(body) < size:
            value = self.stream.recv(size - len(body))
            if not value:
                raise RuntimeError("Truncated browser protocol frame")
            body.extend(value)
        return json.loads(body)

    def command(self, name, parameters):
        self.identifier += 1
        body = json.dumps([0, self.identifier, name, parameters]).encode()
        self.stream.sendall(str(len(body)).encode() + b":" + body)
        reply = self.read()
        if not isinstance(reply, list) or len(reply) != 4 or reply[:2] != [1, self.identifier]:
            raise RuntimeError("Local browser command failed")
        if reply[2] is not None:
            # The protocol code/command contain no page content or private URL.
            raise RuntimeError("Local browser command failed: " + name + "; " + str(reply[2].get("error", "protocol")))
        return reply[3]


def main():
    import pwd
    if os.geteuid() != 0:
        raise RuntimeError("Installed kiosk acceptance requires root")
    config = json.loads(Path("/etc/homelab-kiosk/settings.json").read_text())
    account = pwd.getpwnam(config["user"])
    if account.pw_uid != config["uid"] or account.pw_dir != "/home/" + config["user"]:
        raise RuntimeError("Viewer identity differs from installed settings")
    common = Path(account.pw_dir) / "snap/firefox/common"
    if not common.is_dir() or common.resolve(strict=True) != common:
        raise RuntimeError("Expected the installed viewer Firefox home")
    identifier = uuid.uuid4().hex
    profile = common / ("kiosk-acceptance-" + identifier)
    profile.mkdir(mode=0o700); os.chown(profile, account.pw_uid, account.pw_gid)
    probe = socket.socket(); probe.bind(("localhost", 0)); port = probe.getsockname()[1]; probe.close()
    preferences = profile / "user.js"
    preferences.write_text('user_pref("marionette.port", ' + str(port) + ');\n'
                           'user_pref("marionette.host", "127.0.0.1");\n'
                           'user_pref("datareporting.healthreport.uploadEnabled", false);\n'
                           'user_pref("toolkit.telemetry.enabled", false);\n'
                           'user_pref("browser.sessionstore.resume_from_crash", false);\n')
    os.chown(preferences, account.pw_uid, account.pw_gid); preferences.chmod(0o600)
    unit = "homelab-kiosk-probe-" + identifier + ".service"
    stream = None
    try:
        args = ["systemd-run", "--collect", "--unit=" + unit, "--property=User=" + config["user"],
                "--property=Group=" + config["user"], "--property=MemorySwapMax=0", "--property=MemoryMax=1G",
                "--property=LimitCORE=0", "--property=StandardOutput=null", "--property=StandardError=null",
                "--setenv=HOME=" + account.pw_dir, "--setenv=XDG_RUNTIME_DIR=/run/user/" + str(account.pw_uid),
                "--setenv=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/" + str(account.pw_uid) + "/bus",
                "/snap/bin/firefox", "--headless", "--no-remote", "--marionette", "--profile", str(profile),
                "--private-window", "about:blank"]
        subprocess.run(args, check=True, capture_output=True)
        deadline = time.monotonic() + 45
        while stream is None:
            try:
                stream = socket.create_connection(("localhost", port), timeout=3)
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Temporary browser protocol did not start")
                time.sleep(1)
        stream.settimeout(30)
        browser = Marionette(stream)
        browser.command("WebDriver:NewSession", {"capabilities": {"alwaysMatch": {"acceptInsecureCerts": False}}})
        browser.command("WebDriver:SetTimeouts", {"pageLoad": 20000, "script": 20000, "implicit": 0})
        browser.command("WebDriver:Navigate", {"url": config["url"]})
        script = """const expected=arguments[0],done=arguments[arguments.length-1];
fetch('/api/status',{cache:'no-store'}).then(response=>{
 setTimeout(()=>done({http_status:response.status,at_configured_url:location.href===expected,
 document_ready:document.readyState==='complete',title_present:document.title.length>0,
 app_script_loaded:document.querySelector('script[src="/app.js"]')!==null,
 monitoring_rendered:/\\d+\\s*\\/\\s*\\d+/.test(document.getElementById('source-count')?.textContent||'')}),1000);
}).catch(()=>done({http_status:0}));"""
        reply = browser.command("WebDriver:ExecuteAsyncScript", {"script": script, "args": [config["url"]],
                                    "newSandbox": False, "sandbox": "default", "filename": "kiosk-acceptance", "line": 1})
        result = reply.get("value", reply)
        if result.get("http_status") != 200 or not all(result.get(key) is True for key in
                ("at_configured_url", "document_ready", "title_present", "app_script_loaded", "monitoring_rendered")):
            print(json.dumps({"partial_proof": result}))
            raise RuntimeError("Actual viewer browser did not render current monitoring")
        result["headless_separate_profile"] = True
        result["physical_pen_tested"] = False
        print(json.dumps(result))
    finally:
        if stream is not None:
            stream.close()
        subprocess.run(["systemctl", "stop", unit], capture_output=True)
        # Snap may move its browser into a user app scope. Target only this
        # probe's unique profile and UID, never the production kiosk browser.
        targets = []
        for process in Path("/proc").glob("[0-9]*"):
            try:
                if process.stat().st_uid != account.pw_uid:
                    continue
                arguments = process.joinpath("cmdline").read_bytes().split(b"\0")
                if str(profile).encode() in arguments and b"--headless" in arguments:
                    targets.append((int(process.name), process.joinpath("stat").read_text().split()[21]))
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                pass
        for pid, _ in targets:
            try: os.kill(pid, signal.SIGTERM)
            except ProcessLookupError: pass
        if targets: time.sleep(2)
        for pid, generation in targets:
            process = Path("/proc") / str(pid)
            try:
                if process.joinpath("stat").read_text().split()[21] == generation:
                    os.kill(pid, signal.SIGKILL)
            except (FileNotFoundError, ProcessLookupError): pass
        if profile.resolve(strict=True).parent != common:
            raise RuntimeError("Temporary browser profile escaped its viewer directory")
        shutil.rmtree(profile)


if __name__ == "__main__": main()
