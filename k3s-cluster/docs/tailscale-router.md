# Private phone access through OPNsense

This is a preparation and acceptance plan. It does not establish that the router,
phone or tailnet is configured. Actual interface prefixes, owner identities,
phone addresses, router configuration backups and detailed results stay on NAS.

Use the existing dedicated OPNsense firewall as the first subnet router. Leave
the K3s hosts and their required Nord Double VPN guard unchanged. Advertise only
the canonical network of the inspected LAN interface; do not substitute a whole
private address range. This gives private access to existing LAN service URLs
without publishing Home Assistant, the alarm wall or a chat page on the Internet.

## Proposed configuration

Use the `os-tailscale` community plugin from the router's current package
repository. Tailscale documents GUI installation under System > Firmware >
Plugins with community plugins shown. Do not build the ports tree or upgrade the
whole firewall as part of this change. Check the installed plugin's fields before
applying a proposal. [Official Tailscale OPNsense guide](https://tailscale.com/docs/install/opnsense)

The proposed plugin settings are: advertise one exact LAN subnet; advertise no
exit node; select no exit node; accept no subnet routes from other peers; accept
no Tailscale DNS changes on the router; disable Tailscale SSH; keep default SNAT.
Set Accept DNS explicitly off: upstream currently defaults it on. Current plugin
versions support interactive authentication through the status-page AuthURL,
without a pre-auth key. The owner completes SSO directly; no account is created
automatically and no auth key or password belongs in chat or this repository.
Keep the advanced Login timeout at its default of 10 seconds. Setting it to zero
can prevent OPNsense from completing boot when the Tailscale control plane is
unavailable; automatic reconnection must not make router boot depend indefinitely
on that external service.
[Plugin settings](https://github.com/opnsense/plugins/blob/master/security/tailscale/src/opnsense/mvc/app/models/OPNsense/Tailscale/Settings.xml),
[plugin form and boot-time warning](https://github.com/opnsense/plugins/blob/master/security/tailscale/src/opnsense/mvc/app/controllers/OPNsense/Tailscale/forms/settings.xml),
[plugin authentication changes](https://github.com/opnsense/plugins/blob/master/security/tailscale/pkg-descr)

Replace the tailnet's initial broad access rule with a reviewed policy granting
only the verified owner's phone address access to the inspected LAN. Explicitly
empty legacy ACL and SSH sections; retaining an old wildcard grant would undo
the restriction. Inspect and preserve the existing policy before replacing it;
unrelated existing access needs a separate reviewed migration. Install and verify
the restricted policy before approving the exact advertised route in the admin
console. Confirm that the phone's assigned address still belongs to the intended
SSO owner before using it in a policy or firewall alias. Recheck that binding if
the phone is deleted and enrolled again.
[Access grants](https://tailscale.com/docs/features/access-control/grants),
[subnet routing](https://tailscale.com/docs/features/subnet-routers)

This proposal grants the verified phone every port on the inspected LAN, including
LAN-addressed router administration, NAS and other private services. It is private
LAN access, not a dashboard-only permission. A narrower service-and-port grant
requires its own reviewed destination list. In particular, do not claim that a
rule on `tailscale0` alone restricts router administration reached through its LAN
address: subnet-routed connections use the userspace behavior described below.

Assign `tailscale0` if router-host access is required. Use an alias containing
only the phone's tailnet address, with explicit destination and service ports;
do not add an any-source pass rule. OPNsense/FreeBSD subnet routing uses userspace
netstack by default: TCP and UDP connections to LAN services originate from the
router. Tailnet grants therefore authorize access to those services; do not claim
that a transit-interface PF rule independently preserves the phone's source IP.
[FreeBSD routing semantics](https://tailscale.com/docs/reference/kernel-vs-userspace-routers)

Start with existing outbound connectivity and encrypted DERP relay support.
Create no WAN inbound rule, public port forward, NAT-PMP/UPnP permission or static
NAT optimization. Tailscale lists relayed operation as a valid OPNsense path;
its optional direct-connect workarounds are outside this initial plan.
[Firewall guidance](https://tailscale.com/docs/integrations/firewalls)

For familiar LAN names, propose a restricted DNS nameserver for the local domain
through the inspected router address. Do not override global phone DNS or change
the router's own resolver automatically. Verify both name resolution and the
actual private web page from cellular data before relying on DNS access.

## Pixel setup and acceptance

Install the official Android app and sign in with the same intended owner.
In Android Settings > Network & internet > VPN, open Tailscale's settings and
enable Always-on VPN. This keeps the VPN service running across phone restarts.
For this private-subnet-only design, leave Block connections without VPN off:
Android documents that it blocks traffic outside the VPN, while ordinary phone
Internet intentionally uses its normal connection because no exit node is
selected. This is split private access, not an Internet VPN kill switch.
Android supports only one active VPN, so another phone VPN cannot run beside it.
[Android installation](https://tailscale.com/docs/install/android),
[Android always-on and blocking behavior](https://developer.android.com/develop/connectivity/vpn#always-on),
[other VPN compatibility](https://tailscale.com/docs/reference/faq/other-vpns)

Before changing the gateway, verify its SSH host identity through an existing
trusted console or authenticated router interface. Keep strict known-host
verification. Save and read back a complete configuration backup on NAS, with
any backup encryption password retained privately. The backup is the recovery
point for the gateway; it must precede plugin, firewall or routing changes.
[OPNsense configuration backups](https://docs.opnsense.org/manual/backups.html)

After review and configuration, verify cellular access to the chosen private
service and local DNS, ordinary phone Internet, denial for an unauthorized peer
and an unadvertised network, Wi-Fi/cellular handoff, and phone/service restart
reconnection. Recheck existing LAN access and cluster Double VPN health. These
are acceptance checks, not claims of zero downtime or a completed outage drill.

If acceptance fails, withdraw only the new subnet advertisement and disable the
new Tailscale service/rules. Retain existing WAN/LAN, DHCP, DNS and Nord settings.
Keep the pre-change configuration for controlled recovery. A single router is
still a failure dependency; adding a second subnet router is a later decision.

## Encryption and hybrid key exchange

The Tailscale tunnel encrypts traffic between the phone and subnet router,
including when an encrypted tunnel uses a DERP relay.
[Connection types](https://tailscale.com/docs/reference/connection-types)

Hybrid post-quantum key exchange requires both endpoints to run Tailscale v1.106 or
later. It combines the standard WireGuard handshake with ML-KEM-768; if either endpoint runs an
earlier version, the connection uses the standard WireGuard handshake instead.
The first stable release with this capability is v1.106.3. An upstream release
announcement does not establish that an installed router package or phone client
has this capability.
[Hybrid key exchange announcement](https://tailscale.com/blog/pqc-key-exchange),
[client release notes](https://tailscale.com/changelog)

Keep the router installation owned by OPNsense's package manager and plugin.
Check its configured official package catalogue for an available compatible
version; package publication can lag the upstream client release. Use the normal
reviewed maintenance workflow when that package becomes available. Do not replace
the managed binaries, build ports, add a different package repository or change
the firewall release merely to obtain this feature. Tailscale's released FreeBSD
updater uses the existing `pkg` installation and repository, and does not provide
an alternative precompiled FreeBSD binary update path.
[OPNsense installation guide](https://tailscale.com/docs/install/opnsense),
[official package index](https://pkg.opnsense.org/),
[FreeBSD updater implementation](https://github.com/tailscale/tailscale/blob/v1.106.4/clientupdate/clientupdate.go)

Prefer v1.106.4 or later on the endpoint used to inspect the connection. After
updating both peers to a hybrid-capable stable version, reconnect the phone and
generate traffic to an intended private service. Inspect that actual peer's
entry: `tailscale status --verbose` reports `hybrid-pq`, or
`tailscale status --json` reports `"Protocol": "wg-v1-ts-pqh-v1"` when hybrid
negotiation is in use. A version number alone is not negotiation evidence. Keep
the full peer status and acceptance record on NAS, and recheck private-service
access after the update.
[Negotiation indicators](https://tailscale.com/changelog#2026-12-03)

The tunnel ends at the subnet router. A service reached through a LAN HTTP URL
uses ordinary HTTP on the remaining LAN hop. HTTPS provides separate application
encryption through to its TLS endpoint; a hybrid Tailscale handshake does not
establish that the application connection, LAN hop or another VPN uses the same
key exchange. Verify those boundaries separately when making an end-to-end
encryption claim.
[Subnet-router transport behavior](https://tailscale.com/docs/reference/kernel-vs-userspace-routers)

`tools/tailscale_router_plan.py` renders a side-effect-free proposal and complete
restricted policy from inspected private inputs. It has no installer or CLI and
does not print, persist, authenticate or apply the returned plan. Call it only
inside the protected NAS workflow. Tests use synthetic addresses exclusively.
