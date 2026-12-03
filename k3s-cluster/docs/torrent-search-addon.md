# Stateless downloader search addon

The retained browser and Tor images had startup launchers that waited for the
retired localhost VPN-health endpoint before executing their applications. Both
processes could therefore remain Running without opening their HTTP or SOCKS
listeners after the inner VPN container was removed. Private immutable source
hashes and the classification are retained on NAS.

`tools/rewrite_search_launchers.py` removes only that explicit health-wait block.
The browser's original application exec is retained. Tor retains its original
configuration and exec, with an explicit internal-service SOCKS bind. The host's
required, fail-closed VPN guard provides the outbound policy; no fake health
endpoint, privileged container or added capability is introduced. Unexpected
launcher shapes fail validation instead of silently deleting another loop.

`tools/render_torrent_search.py` renders an independently managed stateless
Deployment in `homelab-download-search`. Browser and Tor stay in the same Pod,
preserving their localhost proxy relationship. Their original nonroot identities
have separate owned temporary directories. Launchers are in a content-versioned,
immutable ConfigMap, and the original inspected image identities remain pinned
and pre-imported. There are no qBittorrent configuration, queue, credentials,
NAS mounts, persistent volumes or service-account tokens in this addon.

The internal `torrent-search` Service exposes the inspected HTTP and SOCKS ports.
Ingress accepts only the qBittorrent workload in `homelab-downloads`; the core
needs a matching narrow egress rule. Public IPv4 egress excludes private,
loopback, link-local, multicast and reserved ranges. DNS permits only CoreDNS,
with ClusterFirst and `ndots:1`. There is no LAN virtual address or public ingress
for the addon. Browser HTML logging is disabled.

Initial rollout uses one pair on an inspected image-ready application host.
This establishes independent restartability, not host-failure availability.
The renderer supports additional explicitly image-ready hosts and distinct-host
replicas after image import and resource checks. The addon has no live NAS
dependency and can rebuild its temporary browser/Tor state after replacement.

The isolated startup and persistent rollout both reached Ready with no restarts.
Actual HTTP health returned 200 and Tor completed the SOCKS5 greeting. A separate
unprivileged caller outside the core namespace resolved the service but was
denied both application ports; its test namespace was then removed. Positive RPC
from the actual core also passed HTTP health and the remote SOCKS greeting. The
verified repaired client's retained `browser_get` function then fetched the
official Debian page successfully through the service and its pair-local Tor
proxy, with HTTP 200 from both API and page. Only status, bounded counts and
hashes were retained; no HTML or credentials were printed and no torrent or file
download was requested. Full qBittorrent plugin search and the separate legal
transfer exercise have their own acceptance records.

Private manifests, service origins, hashes and results are
under `review/infrastructure/qbittorrent/addon-*` on NAS. No listener-only result
should be presented as proof that a search completed.
