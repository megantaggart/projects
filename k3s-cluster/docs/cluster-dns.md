# Guarded cluster DNS and ownership

CoreDNS forwards public lookups through three controlled LAN DNS proxies on the
application hosts. Each proxy sends public DNS through its own required VPN and
resolves the private home domain over LAN. Cluster DNS never lists a raw public
resolver as a fallback.

The forward block uses sequential policy and explicit `failover SERVFAIL REFUSED`.
Network failures also trigger an alternative. A DNS refusal is otherwise a valid
response and does not make an upstream unhealthy. Legitimate NXDOMAIN replies
are preserved. See [CoreDNS forward](https://coredns.io/plugins/forward/).

The installed CoreDNS image passed isolated refusal, SERVFAIL and unreachable-port
tests before the shared Corefile changed. Both existing DNS pods hot reloaded
without replacement. A real primary proxy VPN outage then produced refusal and
successful use of an alternative guarded proxy; the primary was restored.

## Persistent ownership

K3s regenerates its bundled CoreDNS manifest at server startup. A live ConfigMap
patch alone is insufficient: server restarts were observed restoring its default
forwarding line. All three voters therefore have these exact files:

- `/var/lib/rancher/k3s/server/manifests/coredns.yaml.skip`
- `/var/lib/rancher/k3s/server/manifests/homelab-coredns-config.yaml`

The managed addon contains only the CoreDNS Corefile ConfigMap. Its content is
identical on all voters. Skip markers retain the existing DNS Deployment,
Service/RBAC, autoscaler and disruption budget. They do not uninstall CoreDNS.
This is the documented [K3s skip mechanism](https://docs.k3s.io/installation/packaged-components).

A real restart of one voting K3s service, with the other two healthy, verified
that packaged-file regeneration preserves the owned Corefile, existing DNS pod
identities/restart counts and availability resources. The host and Kodi were not
rebooted or restarted by that persistence test.

## Upgrades and replacement servers

CoreDNS vendor updates are now reviewed alongside controlled K3s upgrades; they
are not silently applied by the bundled addon. During a K3s upgrade, inspect the
target release's vendor Deployment, image, Service and RBAC changes and apply the
reviewed changes while retaining the owned Corefile, required host anti-affinity,
at least two replicas and the disruption budget. Validate the target image's
forward syntax and error failover before changing it. Do not remove all skip
markers as an upgrade shortcut.

Every joining or replacement voting server MUST receive the skip marker and the
identical current managed ConfigMap addon BEFORE its first K3s service start.
Otherwise that server can reset the shared Corefile. `tools/k3s_node.py` accepts
an explicit `managed_coredns_manifest` JSON object/string for this purpose and
writes both files before starting K3s. The option is absent for a fresh cluster's
initial default bootstrap. Workers do not receive these server-manifest files.

This CM-only replacement procedure assumes that the existing or restored etcd
datastore already contains the DNS ServiceAccount, RBAC, Service and Deployment.
A completely fresh cluster without an etcd restore must install those vendor
resources first, then apply the managed Corefile ConfigMap last. A skip marker
plus only the ConfigMap would leave that empty cluster without a DNS server.
Do not blindly modify initial `cluster-init` seed plans to use CM-only recovery.

The private recovery entry point is
`review/infrastructure/k3s/dns-recovery.json` on NAS. It references the canonical
managed ConfigMap, complete compatible vendor bootstrap YAML, exact voter files
and availability resource specifications. Validate proxy addresses and versions
before replaying these archives on replacement hardware.

Real Corefiles, private proxy addresses and before/after operational evidence
remain on NAS. Acceptance receipts are under `review/infrastructure/vpn/`, and
canonical recovery material is referenced by the private recovery entry point
above. Only generic code/tests and this lifecycle policy belong in the repository.
