# Local alarm-wall display

The user selected the Dell worker for the HDMI/USB pen-display viewer. It now runs
a minimal Cage Wayland session and Firefox snap for the standalone operational
alarm wall. The normal worker target stays unchanged; no full desktop or display
manager is installed. Cluster, VPN, updates and time services are preserved.

The dedicated account has a locked password, a nologin shell, no administrative
groups and an explicit sshd deny rule. Its private Firefox window uses the LAN
alarm URL without Home Assistant credentials or health-dashboard access. The
viewer profile is local, contains no health records and disables session crash
restore and telemetry. Packages use the existing direct APT update namespace;
ordinary network policy remains required Double VPN.

`homelab-kiosk.service` starts on tty1, uses PAM/logind for its seat and runtime,
and restarts automatically. Firefox snap must use the real user bus supplied by
`dbus-user-session` and `user@UID.service`. A private `dbus-run-session` wrapper
prevents Snap from creating its application cgroup and is not used. Cage gets
display/input access through logind rather than running as root.
The dedicated user's slice has a 2 GB memory cap and zero swap, covering Firefox
Snap's separate app scopes as well as the kiosk session itself. Service-unit
limits alone do not cover browser processes moved into those scopes.

`homelab-kiosk-firewall.service` installs only its own nftables table before the
viewer starts. It permits the viewer UID's loopback and explicit LAN networks,
then rejects other IPv4/IPv6 destinations. Its output-chain priority is **-120**,
before DNS redirection (-110) and Kubernetes Service DNAT (-100). Filtering after
DNAT would reject a LAN service address once it becomes a Pod address. No Pod CIDR
is added to the viewer allowlist; later host VPN and Kubernetes policies still
apply. The allowlist passed an actual viewer-UID wall HTTP200 test and immediate
public TCP rejection.

The wall frontend refreshes status every five seconds and displays lost/stale
monitoring explicitly. The launcher also checks backend reachability and restarts
its browser session after an outage recovers, including an initial connection
error page. A viewer-only 13-second backend block was used to verify automatic
session replacement and successful reconnection; it did not block other users,
the cluster, NAS or the wall backend.

`tools/kiosk_node.py` renders the configuration and runs the launcher/firewall.
`tools/install_kiosk_node.py` applies a reviewed configuration on one explicitly
selected host, after its caller saves before-state on NAS. It does not install
packages, mount NAS or reboot. The actual installation used the existing WSL SSH
route; no NAS credential or mount was added to the Dell.

`tools/kiosk_browser_probe.py` tested a separate private/headless Firefox process
as the same restricted viewer UID. Its temporary loopback Marionette session
verified the configured page, document readiness, frontend script, rendered live
monitoring counters and an API HTTP200 response. Its profile and debug listener
were removed afterwards. Production runs without remote browser automation.

The connected HDMI output was enabled and the visible Cage/Firefox processes
were running. No physical pen interaction was performed. A pen/tablet USB input
device was not detected during acceptance, so attaching/checking that cable and
physical input remains a user-side check. No display rotation or calibration is
claimed.

Before-state, selected host/settings, prior artifacts, installation and acceptance
records are on NAS under
`Health/health-monitor/review/infrastructure/k3s/kiosk-dell/`. The current reviewed
settings and rendered artifacts are in the neighbouring `kiosk-preparation/`
directory. Private addresses and user IDs remain outside this repository.

References: [Cage systemd/logind startup](https://github.com/cage-kiosk/cage/wiki/Starting-Cage-on-boot-with-systemd),
[Cage session guidance](https://github.com/cage-kiosk/cage/wiki/Running-Cage-without-systemd),
[Mozilla Marionette protocol](https://firefox-source-docs.mozilla.org/remote/marionette/Protocol.html).
