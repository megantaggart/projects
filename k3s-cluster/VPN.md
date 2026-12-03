# Host and service Internet policy

## User decisions

Default to Nord double-hop VPN with **no ordinary Internet fallback**. Raise an
alarm when the VPN fails and resume Internet activity after recovery. The user
sets exceptions per service; policy must follow a workload when it moves hosts.
Audiobookshelf, qBittorrent and Kodi explicitly require VPN. LAN-only operations,
NAS playback, cluster traffic, local remote control and SSH stay direct.

OS updates may use ordinary Internet through a restricted, privileged update
network namespace. Do not exempt all HTTPS or all root-owned processes. This
exception does not imply all container images, package registries, AI downloads
or arbitrary installation scripts should bypass VPN.

The default is fail-closed. Earlier discussion of alarmed ordinary-Internet
fallback is superseded. Future explicit per-service exceptions must be implemented
and tested individually, not inferred from a host-wide bypass.

## Implementation and rollout

Stage one Dell worker first, preserving SSH, NAS and cluster paths and arming an
independent local rollback timer before enforcement. Validate actual Nord endpoint
category against its catalogue; use distinct endpoint pairs per host. Credentials
come from the existing downloader's mounted Nord service secret files, transferred
only in memory/stdin to root-private files on the authorised hosts. No credentials
or detailed live plans belong in this repository.

OpenVPN owns the tunnel; a separate nftables guard covers host output and forwarded
traffic. A dedicated routing table retains an unreachable default while the VPN
is down. Public IPv6 is blocked until a VPN IPv6 path is explicitly implemented.
Split DNS resolves the local home domain through LAN DNS and public names through
Nord DNS over the VPN. Preserve unrelated Docker/K3s/firewall tables and enforce
Kubernetes NetworkPolicy before any tunnel forwarding permission.

K3s on every current node and the GPU host's Docker engine have explicit systemd
`Requires` and `After` dependencies on the guard. This holds workload startup if
guard initialization fails; merely ordering the guard before networking does
not propagate that failure. The guard does not require an established Internet
tunnel to permit LAN operation. These drop-ins were applied with running process
identities unchanged, without restarting the engines or control plane.

`tools/workload_vpn_gate.py` applies this step to inspected active K3s/Docker
units. It saves the original drop-ins on NAS before writing, verifies the unit
dependency graph and confirms the processes did not restart. Apply the same gate
before enabling ordinary workloads on a newly joined host. This dependency
check is not a deliberate guard-failure reboot test.

The update namespace has its own LAN resolver, direct routing and restricted
HTTP(S) egress. Native daily APT units use it. Manual OS maintenance uses
`sudo homelab-update apt-get ...`. APT package operations still affect the real
host filesystem; this namespace isolates networking, not the package database.

Generic sources are `tools/vpn_policy.py`, `tools/vpn_runtime.py`,
`tools/install_host_vpn.py` and the private-stdin transport `tools/ssh_admin.py`.
Private plans, preflight, installation and acceptance results are NAS-only beneath
the infrastructure VPN review directory. These sources are not evidence that all
five hosts have completed rollout.

## Acceptance before extending rollout

- Confirm egress uses a selected, provider-verified Double VPN endpoint.
- Keep SSH, GPS time, NAS mounts, cluster API and inter-node networking working.
- Stop the tunnel: host and ordinary pod/container Internet must fail; LAN stays
  available, direct OS updates work, and monitoring raises the correct alarm.
- Check DNS and IPv6 do not provide an unintended direct bypass.
- Restart the tunnel: Internet returns through VPN and the alarm clears.
- Confirm selected Kubernetes deny-egress policies still apply through the VPN.
- Verify boot order, physical uplink changes and network reconnect, not just an
  already-running SSH session. Pin K3s node/flannel identity to the intended LAN
  path before rebooting with a tunnel present.
- Cancel pilot rollback only after acceptance; preserve recovery instructions.

Changing routes can interrupt existing downloads/connections. NAS and local
service access must remain usable. A shared NAS, router, LAN or power outage is
not cured by VPN or application rescheduling.

Provider references: [Nord DNS addresses](https://support.nordvpn.com/hc/en-us/articles/19587726859793-What-are-NordVPN-DNS-server-addresses),
[connection limits](https://support.nordvpn.com/hc/en-us/articles/19476515228305-How-many-devices-can-I-use-with-NordVPN),
and [Gluetun Nord settings](https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/nordvpn.md).
