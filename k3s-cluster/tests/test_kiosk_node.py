"""Synthetic kiosk plan validation; no display or host changes."""

import importlib.util
from pathlib import Path
import unittest

source = Path(__file__).resolve().parents[1] / "tools" / "kiosk_node.py"
spec = importlib.util.spec_from_file_location("kiosk_node", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class KioskPlan(unittest.TestCase):
    def setUp(self):
        self.config = {"uid": 1050, "url": "http://alarm.example.home.arpa:8080/", "allowed_networks": ["192.168.55.0/24"]}

    def test_dedicated_user_and_no_enablement(self):
        plan = module.render(self.config)
        self.assertEqual(plan["state"], "prepared-only-not-installed")
        self.assertFalse(plan["user"]["sudo_access"])
        self.assertTrue(plan["user"]["password_locked"])
        service = plan["files"]["/etc/systemd/system/homelab-kiosk.service"]["content"]
        self.assertIn("User=homelab-kiosk", service)
        self.assertIn("Restart=always", service)
        self.assertIn("PAMName=homelab-kiosk", service)
        self.assertIn("Requires=homelab-kiosk-firewall.service", service)
        self.assertIn("MemorySwapMax=0", service)
        self.assertIn("user@1050.service", service)
        slice_config=plan['files']['/etc/systemd/system/user-1050.slice.d/90-homelab-kiosk.conf']['content']
        self.assertIn('MemoryMax=2G',slice_config)
        self.assertIn('MemorySwapMax=0',slice_config)
        self.assertNotIn("graphical.target", service)
        self.assertNotIn("gnome", str(plan).lower())

    def test_nft_rules_block_all_unselected_ipv4_and_ipv6_for_viewer_uid(self):
        rules = module.firewall(self.config)
        self.assertIn("meta skuid 1050 ip daddr { 127.0.0.0/8, 192.168.55.0/24 } accept", rules)
        self.assertIn("meta skuid 1050 ip6 daddr { ::1/128 } accept", rules)
        self.assertIn("meta skuid 1050 reject", rules)
        self.assertNotIn("flush ruleset", rules)
        unit = module.render(self.config)["files"]["/etc/systemd/system/homelab-kiosk-firewall.service"]["content"]
        self.assertIn("--firewall", unit)
        self.assertIn("RemainAfterExit=yes", unit)

    def test_viewer_allowlist_runs_before_service_dnat_without_allowing_pod_networks(self):
        rules = module.firewall(self.config)
        import re
        priority=int(re.search(r'hook output priority (-?\d+)',rules).group(1))
        self.assertLess(priority,-110)  # before DNS redirect and kube-proxy -100
        self.assertNotIn('10.42.',rules)
        self.assertIn('meta skuid 1050 reject',rules)

    def test_private_url_has_no_credentials_or_token(self):
        for url in ["https://example.com/", "http://user:pass@alarm.home.arpa/", "http://alarm.home.arpa/?token=synthetic", "http://alarm.home.arpa/#secret", "file:///etc/passwd", "http://8.8.8.8/"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                module.render({**self.config, "url": url})

    def test_literal_address_must_match_allowed_network(self):
        module.render({**self.config, "url": "http://192.168.55.5:8080/"})
        with self.assertRaises(ValueError):
            module.render({**self.config, "url": "http://192.168.66.5:8080/"})

    def test_browser_flags_are_separate_arguments_and_use_no_admin_credentials(self):
        arguments = module.browser_argv(self.config)
        self.assertIn("--kiosk", arguments)
        self.assertIn("--private-window", arguments)
        self.assertIn("/snap/bin/firefox", arguments)
        self.assertEqual(arguments[-1], self.config["url"])
        self.assertNotIn("--no-sandbox", arguments)
        self.assertNotIn("/usr/bin/dbus-run-session", arguments)
        self.assertIn("dbus-user-session", module.render(self.config)["required_packages"])

    def test_root_and_public_firewall_exemptions_are_rejected(self):
        for patch in [{"uid": 0}, {"user": "root"}, {"user": "unsafe\nUser=root"}, {"allowed_networks": ["0.0.0.0/0"]}, {"allowed_networks": []}]:
            with self.assertRaises(ValueError):
                module.render({**self.config, **patch})


if __name__ == "__main__":
    unittest.main()
