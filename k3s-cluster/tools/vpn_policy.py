"""Pure rendering for a fail-closed host VPN policy; does not apply host changes.

The caller owns tunnel startup, resolver split-DNS configuration, namespace
creation and interface lifetime. No secrets belong in this configuration.
"""
from __future__ import annotations

import ipaddress
import re


def _name(value, *, interface=False):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", value):
        raise ValueError("invalid kernel identifier")
    if len(value) > (15 if interface else 48):
        raise ValueError("kernel identifier is too long")
    return value


def _networks(values, version):
    result = []
    for value in values:
        network = ipaddress.ip_network(value, strict=True)
        if network.version != version or network.prefixlen == 0:
            raise ValueError("wrong address family or unrestricted network")
        result.append(str(network))
    return sorted(set(result))


def _addresses(values):
    return sorted({str(ipaddress.IPv4Address(value)) for value in values})


def validate_config(config):
    """Return canonical public policy settings or raise ValueError/KeyError."""
    c = dict(config)
    c["table_name"] = _name(c.get("table_name", "homelab_vpn"))
    # nft table names with punctuation require quoting; use a conservative name.
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", c["table_name"]):
        raise ValueError("invalid nft table name")
    for key, default in {
        "tunnel_interface": "hvpn0", "update_host_interface": "hvupd0",
        "update_peer_interface": "eth0",
    }.items():
        c[key] = _name(c.get(key, default), interface=True)
    c["uplink_interface"] = _name(c["uplink_interface"], interface=True)
    if len({c["tunnel_interface"], c["update_host_interface"], c["uplink_interface"]}) != 3:
        raise ValueError("host interfaces must be distinct")
    c["update_namespace"] = _name(c.get("update_namespace", "homelab-update"))
    c["lan_ipv4_cidrs"] = _networks(c["lan_ipv4_cidrs"], 4)
    c["internal_ipv4_cidrs"] = _networks(c["internal_ipv4_cidrs"], 4)
    if not c["lan_ipv4_cidrs"] or not c["internal_ipv4_cidrs"]:
        raise ValueError("explicit LAN and cluster networks are required")
    internal = [ipaddress.ip_network(n) for n in c["internal_ipv4_cidrs"]]
    private_ranges = [ipaddress.ip_network(n) for n in
                      ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    if any(not any(n.subnet_of(private) for private in private_ranges) for n in internal):
        raise ValueError("internal IPv4 exemptions must stay within RFC1918")
    if any(not any(ipaddress.ip_network(n).subnet_of(i) for i in internal)
           for n in c["lan_ipv4_cidrs"]):
        raise ValueError("LAN must be included in internal networks")
    c["allowed_ipv6_lan_cidrs"] = _networks(c.get("allowed_ipv6_lan_cidrs", []), 6)
    c["allow_lan_discovery"] = c.get("allow_lan_discovery", False)
    if not isinstance(c["allow_lan_discovery"], bool):
        raise ValueError("LAN discovery must be an explicit boolean")
    for key in ("update_host_cidr", "update_peer_cidr"):
        value = ipaddress.IPv4Interface(c[key])
        if value.ip in (value.network.network_address, value.network.broadcast_address):
            raise ValueError("namespace address must be a usable host")
        c[key] = str(value)
    host, peer = (ipaddress.IPv4Interface(c[k]) for k in ("update_host_cidr", "update_peer_cidr"))
    if host.network != peer.network or host.ip == peer.ip or host.network.prefixlen != 30:
        raise ValueError("updater requires distinct addresses in one /30")
    if any(host.network.overlaps(n) for n in internal):
        raise ValueError("updater subnet overlaps an internal network")
    c["update_dns"] = _addresses(c["update_dns"])
    if not c["update_dns"] or any(not any(ipaddress.ip_address(a) in n for n in internal)
                                  for a in c["update_dns"]):
        raise ValueError("updater requires explicit internal DNS servers")
    c["lan_dns_allowed_forward_ipv4"] = _addresses(c.get("lan_dns_allowed_forward_ipv4", []))
    if any(not any(ipaddress.ip_address(a) in n for n in internal)
           for a in c["lan_dns_allowed_forward_ipv4"]):
        raise ValueError("forward DNS exception must be internal")
    c["dns_redirect_ipv4"] = c.get("dns_redirect_ipv4")
    if c["dns_redirect_ipv4"] is not None:
        redirect = str(ipaddress.IPv4Address(c["dns_redirect_ipv4"]))
        if (not any(ipaddress.ip_address(redirect) in ipaddress.ip_network(n) for n in c["lan_ipv4_cidrs"])
                or redirect not in c["lan_dns_allowed_forward_ipv4"] or redirect in c["update_dns"]):
            raise ValueError("DNS redirect must use a distinct controlled LAN proxy")
        c["dns_redirect_ipv4"] = redirect
    c["dns_uid"] = int(c["dns_uid"])
    if c["dns_uid"] <= 0:
        raise ValueError("split resolver requires a non-root dedicated UID")
    c["vpn_table"] = int(c.get("vpn_table", 51821))
    c["rule_priority"] = int(c.get("rule_priority", 18000))
    c["direct_mark"] = int(str(c.get("direct_mark", "0x10000000")), 0)
    if not 1000 <= c["vpn_table"] < 2**31 or not 1000 <= c["rule_priority"] <= 30000:
        raise ValueError("reserved or invalid policy routing range")
    if not 0 < c["direct_mark"] <= 0xffffffff or c["direct_mark"] & 0xffff:
        raise ValueError("direct mark must use nonzero upper bits, away from K3s marks")
    endpoints = []
    for endpoint in c["vpn_endpoints"]:
        item = dict(endpoint)
        item["address"] = str(ipaddress.IPv4Address(item["address"]))
        if not ipaddress.ip_address(item["address"]).is_global:
            raise ValueError("VPN transport endpoint must be public IPv4")
        item["port"] = int(item["port"])
        if item["protocol"] not in {"udp", "tcp"} or not 1 <= item["port"] <= 65535:
            raise ValueError("invalid VPN transport protocol or port")
        endpoints.append(item)
    if not endpoints:
        raise ValueError("at least one numeric VPN endpoint is required")
    c["vpn_endpoints"] = endpoints
    return c


def render_nft(config):
    """An owned table; retain unrelated Docker, K3s and host firewall tables.

    This filter does not permit non-VPN Internet via ct established. The update
    namespace can reach approved DNS and HTTP(S), but no other direct protocol.
    Public IPv6 is denied; LAN IPv6/ND is retained explicitly.
    """
    c = validate_config(config)
    peer = str(ipaddress.ip_interface(c["update_peer_cidr"]).ip)
    up, tun, uplink = (c[k] for k in ("update_host_interface", "tunnel_interface", "uplink_interface"))
    mark = hex(c["direct_mark"])
    lines = [f'table inet {c["table_name"]} {{']
    for name, kind, values in (("internal4", "ipv4_addr", c["internal_ipv4_cidrs"]),
                               ("lan4", "ipv4_addr", c["lan_ipv4_cidrs"]),
                               ("update_dns4", "ipv4_addr", c["update_dns"]),
                               ("dns_forward4", "ipv4_addr", c["lan_dns_allowed_forward_ipv4"]),
                               ("lan6", "ipv6_addr", c["allowed_ipv6_lan_cidrs"])):
        # auto-merge accepts explicitly discovered overlapping Docker networks.
        elems = f' elements = {{ {", ".join(values)} }};' if values else ""
        lines.append(f' set {name} {{ type {kind}; flags interval; auto-merge;{elems} }}')
    lines += [
        ' chain preroute { type filter hook prerouting priority -140; policy accept;',
        # Return traffic needs the direct policy mark before reverse-path
        # validation. Otherwise the intentional unreachable VPN default makes
        # even loose rp_filter reject bootstrap and updater replies.
        f'  ct mark & {mark} == {mark} meta mark set meta mark | {mark}',
        f'  iifname "{up}" ip saddr {peer} meta mark set meta mark | {mark}',
        f'  iifname "{up}" ip saddr {peer} ct mark set ct mark | {mark}',
        ' }',
        ' chain output_mark { type route hook output priority -140; policy accept;',
        f'  meta mark & {mark} == {mark} ct mark set ct mark | {mark}',
        ' }',
        ' chain input { type filter hook input priority -10; policy accept;',
        f'  iifname "{tun}" ct state established,related accept',
        f'  iifname "{tun}" counter drop',
        ' }',
        ' chain output { type filter hook output priority -10; policy accept;',
        '  oifname "lo" accept',
        f'  oifname "{uplink}" ip daddr 255.255.255.255 udp sport 68 udp dport 67 accept',
        f'  oifname "{tun}" meta nfproto ipv4 accept',
    ]
    if c["dns_redirect_ipv4"]:
        lines += [
            f'  ip daddr {c["dns_redirect_ipv4"]} udp dport 53 accept',
            f'  ip daddr {c["dns_redirect_ipv4"]} tcp dport 53 accept',
        ]
    lines += [
        f'  ip daddr @lan4 udp dport 53 meta skuid != {c["dns_uid"]} reject',
        f'  ip daddr @lan4 tcp dport 53 meta skuid != {c["dns_uid"]} reject',
        '  ip daddr @internal4 accept',
    ]
    for e in c["vpn_endpoints"]:
        lines.append(f'  oifname "{uplink}" ip daddr {e["address"]} {e["protocol"]} dport {e["port"]} meta mark & {mark} == {mark} accept')
    if c["allow_lan_discovery"]:
        # Only this host's discovery on its physical LAN, never arbitrary
        # multicast forwarding from containers or Internet destinations.
        lines += [
            f'  oifname "{uplink}" ip daddr 224.0.0.251 udp dport 5353 accept',
            f'  oifname "{uplink}" ip daddr 239.255.255.250 udp dport 1900 accept',
            f'  oifname "{uplink}" ip6 daddr ff02::fb udp dport 5353 accept',
            f'  oifname "{uplink}" ip6 daddr ff02::c udp dport 1900 accept',
        ]
    lines += [
        f'  ip6 daddr @lan6 udp dport 53 meta skuid != {c["dns_uid"]} reject',
        f'  ip6 daddr @lan6 tcp dport 53 meta skuid != {c["dns_uid"]} reject',
        '  ip6 daddr @lan6 accept',
        f'  oifname "{uplink}" ip6 daddr {{ fe80::/10, ff02::/16 }} meta l4proto ipv6-icmp icmpv6 type {{ nd-router-solicit, nd-router-advert, nd-neighbor-solicit, nd-neighbor-advert, mld-listener-query, mld-listener-report, mld-listener-done, mld2-listener-report }} accept',
        f'  oifname "{uplink}" ip6 daddr ff02::1:2 udp sport 546 udp dport 547 accept',
        '  counter reject with icmpx type admin-prohibited',
        ' }',
        ' chain forward { type filter hook forward priority -10; policy accept;',
        # A provider tunnel must not become a new inbound path to host, LAN or
        # pod services. Accept only replies to connections initiated locally.
        # Later base chains still enforce Kubernetes NetworkPolicy.
        f'  iifname "{tun}" ct state established,related accept',
        f'  iifname "{tun}" counter drop',
        f'  iifname "{up}" ip saddr {peer} ip daddr @update_dns4 udp dport 53 accept',
        f'  iifname "{up}" ip saddr {peer} ip daddr @update_dns4 tcp dport 53 accept',
        f'  iifname "{up}" ip saddr {peer} oifname "{uplink}" tcp dport {{ 80, 443 }} accept',
        # Only reply traffic is allowed back into the privileged update namespace.
        f'  oifname "{up}" ip daddr {peer} ct state established,related accept',
        f'  iifname "{up}" counter reject with icmpx type admin-prohibited',
        f'  oifname "{up}" counter reject with icmpx type admin-prohibited',
        '  ip daddr @dns_forward4 udp dport 53 accept',
        '  ip daddr @dns_forward4 tcp dport 53 accept',
        '  ip daddr @lan4 udp dport 53 reject',
        '  ip daddr @lan4 tcp dport 53 reject',
        '  ip daddr @internal4 accept',
        f'  oifname "{tun}" meta nfproto ipv4 accept',
        '  ip6 daddr @lan6 udp dport 53 reject',
        '  ip6 daddr @lan6 tcp dport 53 reject',
        '  ip6 daddr @lan6 accept',
        '  counter reject with icmpx type admin-prohibited',
        ' }',
        ' chain postroute { type nat hook postrouting priority 110; policy accept;',
        f'  iifname "{up}" ip saddr {peer} oifname "{uplink}" masquerade',
        f'  oifname "{tun}" meta nfproto ipv4 masquerade',
        ' }',
    ]
    if c["dns_redirect_ipv4"]:
        redirect = c["dns_redirect_ipv4"]
        lines += [
            ' chain dns_output { type nat hook output priority -110; policy accept;',
            f'  ip daddr @update_dns4 udp dport 53 meta skuid != {c["dns_uid"]} dnat ip to {redirect}:53',
            f'  ip daddr @update_dns4 tcp dport 53 meta skuid != {c["dns_uid"]} dnat ip to {redirect}:53',
            ' }',
            ' chain dns_preroute { type nat hook prerouting priority -110; policy accept;',
            f'  iifname != "{up}" ip daddr @update_dns4 udp dport 53 dnat ip to {redirect}:53',
            f'  iifname != "{up}" ip daddr @update_dns4 tcp dport 53 dnat ip to {redirect}:53',
            ' }',
        ]
    lines += ['}']
    return "\n".join(lines) + "\n"


def render_policy_routes(config):
    """Commands for a clean deployment; caller must inspect collisions first.

    Route table always retains an unreachable default. Add the lower-metric
    tunnel default only after authentication; remove it when unhealthy. The
    OpenVPN transport MUST set SO_MARK to direct_mark before socket routing.
    """
    c = validate_config(config)
    table, base = str(c["vpn_table"]), c["rule_priority"]
    result = [["ip", "route", "replace", "unreachable", "default", "metric", "32760", "table", table]]
    # Include the namespace return route; otherwise SNAT replies to its peer
    # would incorrectly follow the VPN default after conntrack de-NAT.
    direct_networks = c["internal_ipv4_cidrs"] + [str(ipaddress.ip_interface(c["update_host_cidr"]).network)]
    if c["allow_lan_discovery"]:
        direct_networks += ["224.0.0.251/32", "239.255.255.250/32"]
    for n, cidr in enumerate(direct_networks):
        result.append(["ip", "rule", "add", "priority", str(base + n), "to", cidr, "lookup", "main"])
    pref = base + len(direct_networks)
    mark = hex(c["direct_mark"])
    result.append(["ip", "rule", "add", "priority", str(pref), "fwmark", f"{mark}/{mark}", "lookup", "main"])
    result.append(["ip", "rule", "add", "priority", str(pref + 1), "lookup", table])
    # Only direct IPv6 LAN routes survive; all public IPv6 is prohibited.
    for n, cidr in enumerate(c["allowed_ipv6_lan_cidrs"] + ["fe80::/10", "ff02::/16"]):
        result.append(["ip", "-6", "rule", "add", "priority", str(base + n), "to", cidr, "lookup", "main"])
    result.append(["ip", "-6", "rule", "add", "priority", str(base + len(c["allowed_ipv6_lan_cidrs"]) + 2), "prohibit"])
    return result


def render_tunnel_route(config, *, healthy):
    c = validate_config(config)
    operation = "replace" if healthy else "del"
    return ["ip", "route", operation, "default", "dev", c["tunnel_interface"],
            "metric", "100", "table", str(c["vpn_table"])]


def render_update_namespace(config):
    """Create a private IPv4 update namespace; requires host IPv4 forwarding.

    Caller must root-create /etc/netns/<name>/resolv.conf with update_dns before
    launching apt through `ip netns exec`; the local host stub is unreachable.
    Commands assume no existing namespace or interfaces. IPv6 is disabled here.
    """
    c = validate_config(config)
    ns, host, peer = (c[k] for k in ("update_namespace", "update_host_interface", "update_peer_interface"))
    gateway = str(ipaddress.ip_interface(c["update_host_cidr"]).ip)
    return [
        ["ip", "netns", "add", ns],
        ["ip", "link", "add", host, "type", "veth", "peer", "name", "hvupdpeer"],
        ["ip", "link", "set", "hvupdpeer", "netns", ns],
        ["ip", "addr", "add", c["update_host_cidr"], "dev", host],
        ["ip", "link", "set", host, "up"],
        ["ip", "-n", ns, "link", "set", "hvupdpeer", "name", peer],
        ["ip", "-n", ns, "addr", "add", c["update_peer_cidr"], "dev", peer],
        ["ip", "-n", ns, "link", "set", "lo", "up"],
        ["ip", "-n", ns, "link", "set", peer, "up"],
        ["ip", "-n", ns, "route", "add", "default", "via", gateway],
        ["ip", "netns", "exec", ns, "sysctl", "-q", "-w", "net.ipv6.conf.all.disable_ipv6=1"],
        ["ip", "netns", "exec", ns, "sysctl", "-q", "-w", "net.ipv6.conf.default.disable_ipv6=1"],
    ]
