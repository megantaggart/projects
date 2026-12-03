"""Pin only the prepared candidate to the existing inner Nord endpoint.

Reads public provider server metadata and connected UDP socket metadata. Does
not read auth files, logs, process argv or restart the existing VPN/downloader.
"""
import ipaddress
import json
import re
import shlex
import subprocess
import sys

p = json.load(sys.stdin)
sys.path.insert(0, "/usr/local/libexec/homelab-downloader")
from service_state import NASStore

def command(args, check=True):
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if check and result.returncode:raise RuntimeError("Inner endpoint metadata inspection failed")
    return result

vpn = json.loads(command(["docker", "inspect", "torrent-desk-vpn"]).stdout)[0]
assert vpn["State"]["Running"] and vpn["State"].get("Health", {}).get("Status") == "healthy"
socket_data = command(["nsenter", "-t", str(vpn["State"]["Pid"]), "-n", "ss", "-u", "-a", "-n", "-p"]).stdout
peers = set()
for line in socket_data.splitlines():
    if "openvpn" not in line.lower():continue
    pairs = re.findall(r"\b((?:[0-9]{1,3}\.){3}[0-9]{1,3}):([0-9]+)\b", line)
    if pairs:
        address, port = pairs[-1]
        if ipaddress.IPv4Address(address).is_global:peers.add((address, int(port)))
directives = command(["docker", "exec", "torrent-desk-vpn", "sed", "-n",
    "-e", "/^remote /p", "-e", "/^verify-x509-name /p", "-e", "/^remote-cert-tls /p",
    "-e", "/^proto /p", "/etc/openvpn/target.ovpn"]).stdout
parsed = [shlex.split(line) for line in directives.splitlines() if line.strip()]
remotes = [(line[1], int(line[2])) for line in parsed if line[0] == "remote"]
assert len(remotes) == 1
address, port = remotes[0]
assert ipaddress.IPv4Address(address).is_global
assert not peers or peers == {(address, port)}
verification = [line for line in parsed if line[0] == "verify-x509-name"]
assert len(verification) <= 1
assert ["remote-cert-tls", "server"] in parsed
verified_hostname = verification[0][1].removeprefix("CN=") if verification else None
if verified_hostname:assert re.fullmatch(r"[a-z0-9-]+\.nordvpn\.com", verified_hostname)
metadata = None
for name in ("/gluetun/servers/nordvpn.json", "/gluetun/servers.json"):
    result = command(["docker", "exec", "torrent-desk-vpn", "cat", name], check=False)
    if result.returncode == 0:
        metadata = json.loads(result.stdout)
        break
matches = []
def contains_address(value):
    if isinstance(value, str):return value == address
    if isinstance(value, dict):return any(contains_address(child) for child in value.values())
    if isinstance(value, list):return any(contains_address(child) for child in value)
    return False
def walk(value):
    if isinstance(value, dict):
        hostname = next((v for k,v in value.items() if k.lower() == "hostname" and isinstance(v,str)), None)
        if hostname and contains_address(value):matches.append(value)
        for child in value.values():walk(child)
    elif isinstance(value, list):
        for child in value:walk(child)
if metadata is not None:walk(metadata)
hostnames = {next(v for k,v in item.items() if k.lower() == "hostname") for item in matches}
if verified_hostname:
    assert not hostnames or hostnames == {verified_hostname}
    hostname = verified_hostname
else:
    assert len(hostnames) == 1
    hostname = hostnames.pop()
assert re.fullmatch(r"[a-z0-9-]+\.nordvpn\.com", hostname)
renderer = {"__name__": "candidate_renderer"}
exec(p["renderer"], renderer)
with NASStore(p["nas_root"], "review/infrastructure/qbittorrent") as store:
    plan = store.read_json("migration-plan.json")
    store.write_json("endpoint-pin-before.json", plan)
    # This NAS plan contains public endpoint/profile metadata. Select only the
    # numeric endpoint fields; never copy service credentials or profile secrets.
    with NASStore(p["nas_root"], "review/infrastructure/vpn") as vpn_store:
        fleet = vpn_store.read_json("host-plan.json")
    outer = {endpoint["address"] for item in fleet.values()
             for endpoint in item["policy"]["vpn_endpoints"]}
    assert address not in outer
    definition = next(item for item in plan["settings"]["containers"] if item["role"] == "vpn")
    original_environment = dict(value.split("=", 1) for value in vpn["Config"].get("Env", []) if "=" in value)
    networks = {str(ipaddress.IPv4Network(value.strip())) for value in
                original_environment.get("FIREWALL_OUTBOUND_SUBNETS", "").split(",") if value.strip()}
    networks.update(plan["settings"]["client_cidrs"])
    private = [ipaddress.IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    assert all(any(ipaddress.IPv4Network(value).subnet_of(parent) for parent in private) for value in networks)
    definition["environment"].update(SERVER_HOSTNAMES=hostname,
        OPENVPN_ENDPOINT_IP=address, OPENVPN_ENDPOINT_PORT=str(port),
        FIREWALL_OUTBOUND_SUBNETS=",".join(sorted(networks)))
    plan["inner_endpoint"] = {"address": address, "port": port, "hostname": hostname,
                              "distinct_from_all_outer_endpoints": True,
                              "public_provider_records": matches,
                              "retained_public_tls_directives": directives.splitlines()}
    plan["status"] = "endpoint-pinned-inactive"
    manifest = renderer["render"](plan["settings"])
    store.write_json("migration-plan.json", plan)
    store.write_json("candidate-inactive.json", manifest)
    store.write_json("inner-endpoint-pin.json", {"vpn_container_id": vpn["Id"], **plan["inner_endpoint"]})
print(json.dumps({"existing_inner_endpoint_pinned": True, "distinct_from_outer_fleet": True,
                  "official_hostname_filter": True, "existing_vpn_restarted": False,
                  "password_token_files_read": False, "candidate_replicas": 0}))
