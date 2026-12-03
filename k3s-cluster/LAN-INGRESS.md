# LAN service addresses

MetalLB native layer-2 mode provides service addresses that can move between the
three wired application hosts. The Pi voters do not run speakers. There is no
BGP/FRR component and no router port forwarding or Internet exposure.

The service pool is a dedicated subnet inside the actual connected LAN, outside
the router's DHCP range. Its private allocation and collision evidence are on
NAS. A free ping/ARP result alone does not establish a DHCP exclusion. The initial
small-block proposal was replaced after inspecting the LAN's larger subnet.

Each application has its own explicitly requested address. Automatic pool
allocation is disabled. `externalTrafficPolicy: Local` restricts announcements
to hosts with a local ready endpoint and preserves client source addresses for
the application NetworkPolicy. Source ranges and an additive ingress policy admit
the inspected LAN. Individual reviewed CNI/flannel gateway `/32`s additionally
admit node-origin operational checks: packet-header evidence confirmed that the
kernel can translate their source address. Whole pod subnets are not admitted.
Existing application authentication and egress policies remain in force.
Application NodePorts are disabled; Kubernetes may allocate its
operational health-check port for the Local traffic policy.

Clinical responses travel directly through the kernel service path into the
protected dashboard processes. No new user-space HTTP proxy, cache, logging or
Kubernetes API-server response path is added. Existing dashboard no-swap,
non-dumpability and read-only NAS protections remain required.

## Installation and recovery

`tools/lan_ingress_admin.py` uses private JSON stdin. Read-only preflight evidence
comes from `tools/ingress_preflight.py`. Both keep detailed results on NAS and emit
only limited status. Never commit live requests, rendered manifests or records.

The official native manifest is pinned to release `v0.16.2`, immutable source
commit and SHA-256. The installer reparses the verified source, restricts
controller/speakers to labelled application hosts, sets resource budgets and uses
immutable image descriptor digests. The standalone base installation allocates no
addresses. Only selected workload-enabled hosts have Kubernetes' default external
load-balancer exclusion removed; Pi exclusions are preserved.
`tools/ingress_host.py` prepares persistent peer-only TCP/UDP 7946 rules
without enabling, disabling or flushing another firewall. It also performs actual
wired ARP duplicate-address probes before initial allocation.

`tools/render_lan_ingress.py` rejects unconfirmed reservations, DHCP overlap,
known address conflicts, public/off-LAN addresses, duplicate application addresses
and unverified/single wired hosts. Its private input includes each physical LAN
interface; advertisements never select a tunnel or container interface.

Activation saves the previous health deployment and verifies both dashboard
replica sets before appending the new allowed Host value. Kubernetes admission
dry-run precedes changes. New objects and the allowed Host change have rollback
handling; original LAN endpoints stay available during acceptance.

Before adding an ingress host, inspect its physical network, extend every
speaker's peer allowlist, pin the software and verify connectivity. Add its label
and node/interface advertisement only afterwards. Update private recovery records
and test outside the cluster. Cluster snapshots retain Kubernetes resources;
host firewall/bootstrap files still need their reviewed reconstruction.

Node DHCP reservations, local DNS names and resilient external Kubernetes API
access remain separate work. Service address failover does not prove exclusive
ownership or recovery of a stateful application's database.

## Acceptance

Check addresses from a workstation outside the K3s nodes: a node-local request
can take the kernel Service path without exercising LAN ARP. Verify authentication
and rejected health writes without printing clinical responses. Confirm all
speakers communicate, record the actual advertiser, withdraw one advertiser with
an independent restoration timer, measure requests during reassignment, then
restore and recheck. A controlled advertiser withdrawal is distinct from powering
off an entire machine. Preserve observed failures and timing in the NAS evidence.

See the [acceptance record and limits](docs/lan-ingress-acceptance.md).

References: [MetalLB installation](https://metallb.io/installation/),
[address pools](https://metallb.io/configuration/_advanced_ipaddresspool_configuration/),
[traffic policies](https://metallb.io/usage/), and
[layer-2 failover](https://metallb.io/concepts/layer2/).
