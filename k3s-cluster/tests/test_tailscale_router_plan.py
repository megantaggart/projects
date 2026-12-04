"""Synthetic private-access proposals; no router, account or network I/O."""
import copy
import ipaddress
import unittest

from tools.tailscale_router_plan import exact_lan, make_plan, phone_policy, verify_phone_policy


class RouterPlanTests(unittest.TestCase):
    def plan(self, **options):
        return make_plan("192.168.50.1/24", "100.101.102.103", owner_identity="owner@example.invalid", **options)

    def test_exact_connected_prefix_and_private_route_have_one_owner_phone(self):
        plan = self.plan(expected_route="192.168.50.0/24")
        self.assertEqual(plan["lan_route"], "192.168.50.0/24")
        self.assertFalse(plan["applied"])
        self.assertEqual(plan["tailnet_policy"], {"acls": [], "grants": [
            {"src": ["100.101.102.103/32"], "dst": ["192.168.50.0/24"], "ip": ["*"]}], "ssh": []})
        self.assertEqual(plan["dns"]["nameserver"], "192.168.50.1")
        self.assertFalse(plan["dns"]["override_global_nameservers"])

    def test_network_alignment_covers_multiple_physical_and_service_ranges_exactly(self):
        interface = exact_lan("172.20.14.1/22", "172.20.12.0/22")
        self.assertIn(ipaddress.ip_address("172.20.14.42"), interface.network)
        self.assertIn(ipaddress.ip_address("172.20.15.42"), interface.network)
        self.assertNotIn(ipaddress.ip_address("172.20.16.1"), interface.network)
        self.assertEqual(str(interface.network), "172.20.12.0/22")
        with self.assertRaises(ValueError): exact_lan("172.20.14.1/22", "172.20.0.0/16")

    def test_broad_public_ipv6_missing_mask_and_network_endpoints_refuse(self):
        for value in ("10.1.2.3/8", "0.0.0.0/0", "8.8.8.8/24", "192.168.50.1",
                      "192.168.50.0/24", "192.168.50.255/24", "2001:db8::1/64"):
            with self.subTest(value=value), self.assertRaises(ValueError): exact_lan(value)

    def test_no_exit_dns_override_ssh_nat_or_cluster_vpn_changes(self):
        plan = self.plan()
        settings = plan["plugin_settings"]
        self.assertEqual(settings["loginTimeout"], 10)
        for key in ("advertiseExitNode", "acceptSubnetRoutes", "acceptDNS", "enableSSH", "disableSNAT"):
            self.assertIs(settings[key], False)
        self.assertEqual(settings["useExitNode"], "")
        for key in ("wan_inbound_rule", "public_port_forward", "nat_pmp_change", "upnp_change"):
            self.assertIs(plan["firewall"][key], False)
        self.assertFalse(plan["transport"]["cluster_vpn_policy_changes"])
        self.assertTrue(plan["transport"]["derp_allowed"])
        self.assertFalse(plan["preauth_key_required"])

    def test_phone_always_on_does_not_turn_split_tunnel_into_internet_lockdown(self):
        phone = self.plan()["phone"]
        self.assertTrue(phone["always_on_vpn"])
        self.assertFalse(phone["block_connections_without_vpn"])
        self.assertIsNone(phone["exit_node"])

    def test_wrong_phone_identity_and_reserved_dns_address_refuse(self):
        for phone in ("*", "100.64.0.0/10", "192.168.50.2", "8.8.8.8", "100.100.100.100", None):
            with self.subTest(phone=phone), self.assertRaises(ValueError):
                make_plan("192.168.50.1/24", phone, owner_identity="owner@example.invalid")
        for owner in ("*", "owner", "owner@domain\nsecret", None):
            with self.subTest(owner=owner), self.assertRaises(ValueError):
                make_plan("192.168.50.1/24", "100.101.102.103", owner_identity=owner)

    def test_default_allow_all_and_broader_routes_cannot_be_merged_into_policy(self):
        policy = phone_policy("100.101.102.103", "192.168.50.0/24")
        verify_phone_policy(policy, "100.101.102.103", "192.168.50.0/24")
        changes = []
        altered = copy.deepcopy(policy); altered["acls"] = [{"action": "accept", "src": ["*"], "dst": ["*:*"]}]; changes.append(altered)
        altered = copy.deepcopy(policy); del altered["acls"]; changes.append(altered)
        altered = copy.deepcopy(policy); altered["grants"][0]["dst"] = ["192.168.0.0/16"]; changes.append(altered)
        altered = copy.deepcopy(policy); altered["grants"][0]["src"] = ["*"]; changes.append(altered)
        altered = copy.deepcopy(policy); altered["grants"].append({"src": ["*"], "dst": ["*"], "ip": ["*"]}); changes.append(altered)
        for changed in changes:
            with self.subTest(policy=changed), self.assertRaises(ValueError):
                verify_phone_policy(changed, "100.101.102.103", "192.168.50.0/24")


if __name__ == "__main__":
    unittest.main()
