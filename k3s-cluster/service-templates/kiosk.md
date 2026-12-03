# Minimal local alarm-wall viewer

Prepared only. No kiosk user, GUI installation, autologin or service enablement
has been performed. The former mini PC is the proposed display host, pending the
parent's deployment review and final host/URL choice.

Read-only inspection on 3 December found Intel `i915`, three DRM display outputs
and no connected screen. Cage, Mesa, libseat, PAM/systemd integration and the
official Firefox snap are already installed. Reuse that maintained browser and
the small Wayland compositor; no full GNOME desktop or Chromium installation is
needed. HDMI picture and USB pen input remain physical acceptance checks once
the Huion is attached.

`../tools/kiosk_node.py` renders a root-owned configuration plan from private JSON
with `uid`, `url`, `allowed_networks` and optional `user`. It does not install or
enable anything. Use a dedicated locked account with no sudo and a separate
Firefox profile under its snap user-data folder. The initial target is the
read-only LAN alarm wall. No Home Assistant administrator account, password or
API token is needed for that screen.

The plan supplies a Cage/Firefox system service, a dedicated PAM/logind stack,
TTY1 session, browser crash restart, bounded memory/process settings and a small
recovery launcher. A failed initial page load is retried when the wall URL becomes
available: the launcher restarts the session on a failed-to-healthy transition.
The wall page itself should continue displaying stale/offline telemetry while
its data source is unavailable. Firefox private mode avoids keeping browser
history and session login state; use the native read-only wall initially rather
than depending on an HA administrator session.

A separate nftables output table restricts the dedicated viewer UID to explicit
LAN networks plus loopback for IPv4 and IPv6. Apply and verify this before
starting the viewer; it is stronger than trusting browser settings or a cgroup
filter alone when a snap launcher creates additional process scopes. It does not
flush or replace K3s/Docker/VPN firewall rules. Do not reuse this viewer UID for
other services. DNS is local; no public URLs or credentials in URLs are accepted.

Deployment review must verify the dedicated UID/home/group, package availability,
PAM runtime-directory ownership, Firefox snap/Wayland permissions, nft syntax and
actual blocked public egress. Snap's confined launcher requires its normal
privilege transition, so blindly adding systemd `NoNewPrivileges` or an overly
restrictive filesystem namespace can prevent startup. Keep browser sandboxing
enabled; do not add `--no-sandbox` as a display workaround.

Back up any replaced system files privately on NAS. Enable the dedicated service
under `multi-user.target` after review; leave the host's headless default target
and K3s role intact. The service takes TTY1 from getty and switches to that VT;
SSH remains the administration route. On rollback, disable the kiosk unit and
restore the previous getty configuration, dedicated firewall and saved files.

Six synthetic renderer/security tests pass, and the rendered unit passed
`systemd-analyze verify` on the intended host. This establishes config syntax,
not successful physical display, pen mapping or browser runtime. Test unplug and
replug, browser exit, backend outage/recovery, host reboot, and ordinary cluster
load with the actual screen before claiming unattended kiosk readiness.

References: [Cage systemd startup](https://github.com/cage-kiosk/cage/wiki/Starting-Cage-on-boot-with-systemd)
and [Mozilla kiosk mode](https://support.mozilla.org/en-US/kb/firefox-enterprise-kiosk-mode).
