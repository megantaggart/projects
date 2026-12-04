# Continuous operational availability checks

Two voting hosts run independent protected observers. Each uses only its own
existing K3s configuration; no kubeconfig or datastore credential is copied to
another host. Their 30-second timers are separate from the clock, VPN and device
collector probes. Runtime output contains timestamps and booleans only.

`tools/availability_probe.py` checks the local Kubernetes API readiness endpoint,
the exact expected NodeReady roster, and the expected voting membership with all
voters Ready. A loopback etcd readiness check must explicitly confirm a
linearizable read. A healthy process alone cannot establish API readiness or
quorum. This is a current operational check, not a datastore restore test or a
prediction that another node failure would be safe under every partition.

Fixed frontend probes accept only the health application's `/healthz`, the
alarm wall's `/api/status`, Audiobookshelf's `/ping` and the downloader's fixed
version API route plus the same origin's static root. Redirects and environment
proxy discovery are disabled. The health probe accepts the small operational storage-ready response;
it never reads clinical APIs. A current warning on the wall still establishes
that the alarm frontend is available; it does not make the overall wall green.
Private targets and expected membership are rendered on NAS, outside the repo.

Audiobookshelf must return its small successful ping response. The downloader
probe reads only HTTP status, without a response body or credentials. Its static
root must return 200, and the version API must respond with 200, 401 or 403,
before availability is healthy. A Host-validation failure returning 401 on both
paths is therefore an outage rather than a false all-clear. A separate
authentication-policy receipt is healthy only for API status 401 or 403. The
presence of an unauthenticated LAN bypass therefore raises a clear policy warning
without falsely reporting a service outage. These checks do not verify a book
stream, torrent transfer, external peer connectivity or download completion.
Availability and authentication use one shared version-API observation per URL
on each poll; the root status is an additional availability gate. A timeout cannot
contradict a successful authentication-denial response
from a separate request and create a false bypass warning.

Node-origin traffic can receive a different authentication response from a real
LAN client. Before the repair, an external LAN check returned API200 while both
cluster observers received 403. Their authentication sources therefore carried
the explicit `known_lan_authentication_bypass` flag, backed by external evidence
on NAS; a node's denial could not clear that known warning. On 4 December 2026,
a fresh external LAN check proved root200, cookie-free API403 and a fresh normal
password login with authenticated API200. Only then were both observers' flags
cleared. Future clearing likewise requires fresh external denial and successful
normal login. Endpoint availability continues to be measured on every poll.
The collector's separate status-publication recovery preserves saved failures;
this authentication acceptance does not establish an overall green wall.

`tools/availability_node.py` installs the bounded oneshot and receipt sources.
`tools/upgrade_availability_probe.py` updates only its executable after saving
the inspected before-state on NAS, preserving configuration and the running
exporter. It serializes against the timer and verifies fresh receipts.
The unit has a read-only filesystem except its runtime receipt directory, no
capabilities, no swap/core dumps, a 192 MiB memory limit and a 25% CPU ceiling.
It does not modify cluster networking, restart applications or reboot the host.
Initial checks must be fresh before the installer enables recurring observation.
By default they must also all be healthy. Explicit enrollment of a reviewed
existing fault preserves that fault in the receipt and acceptance result; it
never records the rollout as an all-healthy acceptance.

Fresh successful API/quorum observations from either observer prevent a false
global outage when the other observer fails. Stale healthy observations are
excluded. An inconsistent live observer raises a separate warning. Missing or
unhealthy Ready/voter observations warn about reduced availability margin.
Synthetic `promtool` cases cover alternate-observer survival, both failing,
stale healthy data, reduced node/voter margin and recovery.

The first live rollout passed all twelve checks across both observers. Endpoint
changes are accepted only after both observer paths work; a failed change
restores the prior private configuration. LAN workstation success alone does not
prove node-origin access: service translation can use a node's explicit CNI or
Flannel interface address. Any required policy additions must be restricted to
inspected node gateway /32 addresses and the wall's one TCP port.

## Firewall persistence correction

The new health frontend check detected an unavailable original LAN health URL.
Its agent-local relay and cluster upstream answered, but the active native UFW
configuration lacked the required LAN/address/port rule. A controlled TCP-only
test showed incoming SYN packets without a reply. After adding the narrow
persistent UFW rule, the handshake and operational endpoint succeeded from both
observers and the workstation. The relay's own LAN restriction remains in place.

`tools/service_migration_view.py --firewall` now records that exact persistent
native UFW rule when UFW is installed, without enabling or disabling UFW. This
evidence establishes the missing rule as the fault; it does not establish when
or why the rule was absent. Before/after headers, counters and configurations
are retained on NAS. No HTTP payloads were captured and no clinical APIs were
used in this investigation.
