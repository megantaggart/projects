"""Synthetic end-to-end fixed-upstream relay and framing checks."""

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
import socket
import subprocess
import sys
import threading
import unittest
from unittest import mock

source = Path(__file__).resolve().parents[1] / "tools" / "service_migration_view.py"
spec = importlib.util.spec_from_file_location("service_migration_view", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Relay(unittest.TestCase):
    def setUp(self):
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                if self.path == "/api/data" and self.headers.get("Authorization") != "Basic synthetic":
                    self.send_response(401); self.send_header("Content-Length", "0"); self.end_headers(); return
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close, X-Remove")
                self.send_header("X-Remove", "synthetic")
                self.end_headers()
                self.wfile.write(b"9\r\nsynthetic\r\n0\r\n\r\n")
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.config = {"bind_ip": "127.0.0.1", "port": free_port(), "upstream_ip": "127.0.0.1", "upstream_port": self.upstream.server_port, "allowed_hosts": ["127.0.0.1"], "lan_cidr": "127.0.0.0/8"}
        self.relay = module.make_server(self.config)
        self.threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in [self.upstream, self.relay]]
        for thread in self.threads: thread.start()

    def tearDown(self):
        self.relay.shutdown(); self.relay.server_close()
        self.upstream.shutdown(); self.upstream.server_close()
        for thread in self.threads: thread.join(timeout=2)

    def request(self, path, headers=None):
        connection = HTTPConnection("127.0.0.1", self.config["port"], timeout=3)
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        result = response.status, dict(response.headers), response.read()
        connection.close()
        return result

    def test_chunked_upstream_decoded_and_hop_headers_removed(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"synthetic")
        self.assertNotIn("Transfer-Encoding", headers)
        self.assertNotIn("X-Remove", headers)
        self.assertEqual(headers["Connection"], "close")

    def test_existing_auth_required_and_forwarded(self):
        self.assertEqual(self.request("/api/data")[0], 401)
        self.assertEqual(self.request("/api/data", {"Authorization": "Basic synthetic"})[0], 200)

    def test_no_arbitrary_upstream_or_host(self):
        self.assertEqual(self.request("http://example.com/")[0], 400)
        self.assertEqual(self.request("/", {"Host": "example.com"})[0], 403)

    def test_unit_and_config_enforce_data_boundary(self):
        unit = module.render_unit()
        for text in ["MemorySwapMax=0", "LimitCORE=0", "StandardOutput=null", "StandardError=null", "DynamicUser=yes", "WorkingDirectory=/run/"]:
            self.assertIn(text, unit)
        self.assertNotIn("kubectl", unit)
        with self.assertRaises(ValueError):
            module.validate({**self.config, "upstream_ip": "8.8.8.8"})

    def test_firewall_mode_persists_exact_native_ufw_allow_without_enabling_it(self):
        with mock.patch.object(module, 'protect_process'), mock.patch.object(module, 'load_settings', return_value=self.config), mock.patch.object(module.shutil, 'which', return_value='/usr/sbin/ufw'), mock.patch.object(module.subprocess, 'run', return_value=mock.Mock(returncode=0)) as run, mock.patch.object(sys, 'argv', ['relay', '--firewall']):
            module.main()
        commands = [call.args[0] for call in run.call_args_list]
        native = [command for command in commands if command[0] == 'ufw']
        self.assertEqual(native, [['ufw', 'allow', 'from', self.config['lan_cidr'], 'to', self.config['bind_ip'], 'port', str(self.config['port']), 'proto', 'tcp']])
        self.assertFalse(any('disable' in command or 'enable' in command for command in commands))
        applied = next(call.kwargs['input'] for call in run.call_args_list if call.args[0] == ['nft', '-f', '-'])
        self.assertIn('reject', applied)

    def test_relay_dumpability_failure_prevents_start(self):
        library = mock.Mock()
        library.prctl.side_effect = [0, 1]
        limits = mock.Mock()
        limits.RLIMIT_CORE = 4
        with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(sys.modules, {"resource": limits}), mock.patch.object(module.ctypes, "CDLL", return_value=library):
            with self.assertRaises(RuntimeError):
                module.protect_process()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Actual Linux kernel check")
    def test_relay_actual_kernel_dumpability_zero(self):
        script = "import importlib.util,ctypes;spec=importlib.util.spec_from_file_location('relay'," + repr(str(source)) + ");m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);m.protect_process();assert ctypes.CDLL(None).prctl(3,0,0,0,0)==0"
        result = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
