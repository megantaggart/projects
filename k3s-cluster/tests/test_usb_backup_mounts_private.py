"""Synthetic mount scope and secret-transport regressions; no live operations."""
import base64
import copy
import io
import json
from pathlib import Path
import sys
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import credential_nas_mount as helper
import private_admin_input
import rollout_host_vpn as transport
import usb_backup_mounts_private as mounts


def plan():
    return {"source": "//example.invalid/share",
            "evidence_source": "//example.invalid/share/Health/health-monitor/review/infrastructure/nas-backup",
            "credential_reference": "/etc/synthetic-bootstrap", "security_options": {"vers": "3.1.1", "sec": "ntlmssp"}}


class BootstrapTests(unittest.TestCase):
    def test_exact_evidence_scope_and_no_inline_credentials_are_required(self):
        mounts.validate_plan(plan())
        for changed in ({"source": "//user:private@example.invalid/share"},
                        {"source": "//example.invalid/share/../outside"},
                        {"evidence_source": "//example.invalid/share/Health"},
                        {"credential_reference": "relative"}, {"credential_reference": "/etc/../private"},
                        {"security_options": {"password": "synthetic"}}, {"security_options": {"sec": "none"}}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                mounts.validate_plan({**plan(), **changed})

    def test_source_is_ro_evidence_rw_with_strict_shared_security_flags(self):
        for readonly in (True, False):
            options = helper.options(mounts.mount_options(helper, plan(), "/etc/synthetic-bootstrap", readonly))
            self.assertIn("ro" if readonly else "rw", options)
            self.assertNotIn("rw" if readonly else "ro", options)
            self.assertTrue({"perm", "nounix", "forceuid", "forcegid", "nosuid", "nodev", "noexec", "_netdev", "nofail"} <= options.keys())
            self.assertEqual((options["uid"], options["gid"], options["file_mode"], options["dir_mode"]),
                             ("1000", "1000", "0600", "0700"))
            self.assertNotIn("password", options); self.assertNotIn("username", options)

    def test_paired_units_order_network_only_on_mount_and_keep_automount_present(self):
        def escape(args):
            suffix = next(v.split("=", 1)[1] for v in args if v.startswith("--suffix="))
            return args[-1].lstrip("/").replace("-", r"\x2d").replace("/", "-") + "." + suffix
        with patch.object(helper, "run", side_effect=escape):
            rendered = mounts.units(helper, plan(), "/etc/synthetic-bootstrap")
        self.assertEqual(len(rendered), 4)
        for name, body in rendered.items():
            if name.endswith(".automount"):
                self.assertNotIn("network-online", body)
                self.assertIn("DirectoryMode=0700", body); self.assertIn("TimeoutIdleSec=0", body)
                self.assertIn("WantedBy=multi-user.target", body)
            else:
                self.assertIn("After=network-online.target", body)
                self.assertIn("nofail", body); self.assertIn("credentials=/etc/synthetic-bootstrap", body)

    def controller(self, host):
        before = {"core_pattern_before": "|/synthetic-prior-handler", "unit_metadata": []}
        secret = base64.b64encode(b"username=synthetic\npassword=synthetic-only\n").decode()
        actions = []
        def invoke(target, payload, **kw):
            actions.append((target, copy.deepcopy(payload), kw))
            if payload["action"] == "discover": return plan()
            if payload["action"] == "inspect": return before
            if payload["action"] == "privacy": return {"core_output_disabled": True}
            if payload["action"] == "export": return {"credential_b64": secret}
            self.assertEqual(payload["action"], "apply")
            return {"source_mount_verified": True, "credential_values_recorded": False}
        with patch.object(mounts, "protect"), \
             patch.object(private_admin_input, "read_request", return_value={"host": host, "ssh_password": "synthetic-os-auth"}), \
             patch.object(mounts, "private_ssh", side_effect=invoke), \
             patch.object(transport, "archive") as archive, \
             patch.object(transport, "ssh_python", return_value={"evidence_directory_ready": True}), \
             patch.object(sys, "stdout", io.StringIO()) as output:
            mounts.main()
        archived = repr(archive.call_args_list)
        self.assertNotIn(secret, archived); self.assertNotIn("synthetic-only", archived)
        self.assertNotIn("synthetic-os-auth", archived)
        self.assertNotIn(secret, output.getvalue())
        return actions

    def test_worker_secret_stays_unarchived_and_only_target_gets_os_sudo_auth(self):
        actions = self.controller("k3s-worker-01.home.arpa")
        self.assertEqual(sum(p["action"] == "export" for _, p, _ in actions), 1)
        for host, payload, keyword in actions:
            self.assertEqual(keyword["password"], "synthetic-os-auth" if host == "k3s-worker-01.home.arpa" else None)
            if "credential_b64" in payload:
                self.assertEqual((host, payload["action"]), ("k3s-worker-01.home.arpa", "apply"))
        target_privacy = next(i for i, (h, p, _) in enumerate(actions) if h == "k3s-worker-01.home.arpa" and p["action"] == "privacy")
        export = next(i for i, (_, p, _) in enumerate(actions) if p["action"] == "export")
        self.assertLess(target_privacy, export)

    def test_cp01_reuses_reference_without_exporting_or_copying_credentials(self):
        actions = self.controller(mounts.SOURCE_HOST)
        self.assertFalse(any(p["action"] == "export" or "credential_b64" in p for _, p, _ in actions))
        self.assertTrue(all(kw["password"] is None for _, _, kw in actions))

    def test_authenticated_launcher_enters_guarded_unit_before_parsing_stdin(self):
        with patch.object(mounts.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout='{"source_mount_verified":true}')) as run:
            mounts.private_ssh("k3s-worker-01.home.arpa", {"credential_b64": "synthetic"}, password="synthetic-os-auth")
        args = run.call_args
        self.assertEqual(args.kwargs["input"].split("\n", 1), ["synthetic-os-auth", '{"credential_b64": "synthetic"}'])
        self.assertNotIn("synthetic-os-auth", repr(args.args))
        self.assertNotIn("synthetic", repr(args.args))
        self.assertIn("os.read(0,1)", mounts.AUTH_WRAPPER)
        self.assertNotIn("json.load", mounts.AUTH_WRAPPER)
        self.assertIn("subprocess.call(COMMAND_LITERAL)", mounts.AUTH_WRAPPER)
        self.assertIn("MemorySwapMax=0", args.args[0][-1]); self.assertIn("LimitCORE=0", args.args[0][-1])

    def test_embedded_worker_loader_compiles(self):
        compile(mounts.LOADER, "synthetic-loader", "exec")
        compile(mounts.AUTH_WRAPPER.replace("COMMAND_LITERAL", repr(["synthetic", "command"])), "synthetic-auth", "exec")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process guards")
    def test_streaming_auth_leaves_entire_json_for_guarded_child(self):
        prefix = """
import os,sys,types
fake=types.ModuleType('subprocess')
fake.run=lambda *args,**kwargs:types.SimpleNamespace(returncode=0)
def child(args):
 assert os.read(0,4096)==b'{"credential_b64":"synthetic-only"}'
 print('synthetic-stream-preserved')
 return 0
fake.call=child
sys.modules['subprocess']=fake
"""
        script = prefix + mounts.AUTH_WRAPPER.replace("COMMAND_LITERAL", repr(["synthetic-child"]))
        result = subprocess.run([sys.executable, "-B", "-c", script],
                                input='synthetic-os-auth\n{"credential_b64":"synthetic-only"}',
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "synthetic-stream-preserved")

    def test_public_nas_helpers_are_injected_without_installed_modules(self):
        tools = Path(__file__).resolve().parents[1] / "tools"
        sources = {name: (tools / (name + ".py")).read_text() for name in mounts.NAS_MODULES}
        with patch.dict(sys.modules):
            for name in mounts.NAS_MODULES: sys.modules.pop(name, None)
            mounts.load_nas_modules(sources)
            self.assertTrue(callable(sys.modules["service_state"].NASStore))
            self.assertTrue(callable(sys.modules["backup_k3s"].require_network_fd))
        with self.assertRaises(ValueError): mounts.load_nas_modules({})


if __name__ == "__main__": unittest.main()
