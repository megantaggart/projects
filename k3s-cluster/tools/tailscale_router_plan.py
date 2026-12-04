"""Pure OPNsense/phone proposal; never installs, authenticates or changes routes.

Actual arguments and returned plans are private operational metadata. The caller
must keep them in its protected process and archive them on NAS, never stdout.
"""
from __future__ import annotations

import ipaddress
import re


RFC1918 = tuple(ipaddress.ip_network(value) for value in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
TAILNET = ipaddress.ip_network("100.64.0.0/10")


def exact_lan(lan_interface, expected_route=None):
    """Derive the single inspected interface's prefix, never infer a /8."""
    if not isinstance(lan_interface, str):
        raise ValueError("An inspected IPv4 LAN interface is required")
    interface = ipaddress.IPv4Interface(lan_interface)
    network = interface.network
    if (str(interface) != lan_interface or not 16 <= network.prefixlen <= 30
            or not any(network.subnet_of(private) for private in RFC1918)
            or interface.ip in (network.network_address, network.broadcast_address)):
        raise ValueError("A bounded exact RFC1918 LAN interface is required")
    if expected_route is not None and str(network) != expected_route:
        raise ValueError("The requested advertisement differs from the inspected LAN")
    return interface


def phone_address(value):
    if not isinstance(value, str):
        raise ValueError("The verified phone's tailnet IPv4 address is required")
    address = ipaddress.IPv4Address(value)
    if str(address) != value or address not in TAILNET or str(address) == "100.100.100.100":
        raise ValueError("The source must be the phone's assigned tailnet address")
    return str(address)


def phone_policy(phone_ipv4, lan_route):
    """A complete policy baseline; never merge with a default allow-all rule."""
    phone = phone_address(phone_ipv4)
    network = ipaddress.IPv4Network(lan_route, strict=True)
    if not 16 <= network.prefixlen <= 30 or not any(network.subnet_of(private) for private in RFC1918):
        raise ValueError("Only the bounded private LAN can be permitted")
    return {"acls": [], "grants": [{"src": [phone + "/32"], "dst": [str(network)], "ip": ["*"]}],
            "ssh": []}


def verify_phone_policy(policy, phone_ipv4, lan_route):
    if policy != phone_policy(phone_ipv4, lan_route):
        raise ValueError("The policy contains broader or unrelated permissions")


def make_plan(lan_interface, phone_ipv4, *, owner_identity, expected_route=None, dns_domain="home.arpa"):
    """Render settings after separately verifying the phone belongs to its owner.

    The model is a review proposal rather than an API payload or deployment
    receipt. Plugin field names follow upstream Settings.xml; GUI ArrayField
    UUIDs, authentication state and firewall rule IDs are deliberately absent.
    """
    interface = exact_lan(lan_interface, expected_route)
    phone = phone_address(phone_ipv4)
    if (not isinstance(owner_identity, str) or not 3 <= len(owner_identity) <= 254
            or "@" not in owner_identity or any(character.isspace() for character in owner_identity)
            or any(character in owner_identity for character in "*\x00\r\n")):
        raise ValueError("The verified owner's SSO identity is required")
    if not isinstance(dns_domain, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,250}[a-z0-9])?", dns_domain):
        raise ValueError("A restricted local DNS domain is required")
    route = str(interface.network)
    return {
        "schema": "opnsense-tailscale-proposal-v1", "applied": False,
        "platform": "OPNsense", "plugin": "os-tailscale", "owner_identity": owner_identity,
        "phone_ipv4": phone, "lan_route": route,
        "plugin_settings": {
            "enabled": True, "loginTimeout": 10, "advertiseExitNode": False, "useExitNode": "",
            "acceptSubnetRoutes": False, "acceptDNS": False, "enableSSH": False,
            "disableSNAT": False,
            "subnets": [{"subnet": route, "description": "Private owner phone LAN access"}],
        },
        "authentication": "interactive_owner_sso", "preauth_key_required": False,
        "tailnet_policy": phone_policy(phone, route),
        "dns": {"restricted_domain": dns_domain, "nameserver": str(interface.ip),
                "override_global_nameservers": False},
        "firewall": {
            "interface": "tailscale0", "source_alias_members": [phone + "/32"],
            "permitted_private_destination": route, "wan_inbound_rule": False,
            "public_port_forward": False, "nat_pmp_change": False, "upnp_change": False,
            "subnet_authorization": "tailnet_policy",
            "router_host_access": "only_explicitly_reviewed_ports_from_phone_alias",
        },
        "transport": {"outbound_initiated": True, "derp_allowed": True, "exit_node": False,
                      "cluster_vpn_policy_changes": False},
        "phone": {"platform": "Android", "always_on_vpn": True,
                  "block_connections_without_vpn": False, "exit_node": None},
        "required_before_changes": ["verified_router_host_identity", "flushed_verified_configuration_backup_on_nas",
                                    "installed_plugin_schema_review", "verified_phone_owner_and_tailnet_address",
                                    "reviewed_exact_route_and_complete_tailnet_policy"],
        "acceptance": ["cellular_private_service_and_dns", "ordinary_phone_internet",
                       "unauthorized_peer_denied", "unadvertised_network_denied", "wifi_cellular_reconnect",
                       "phone_restart_reconnect", "router_service_restart_reconnect",
                       "existing_lan_and_cluster_double_vpn_unchanged"],
    }
