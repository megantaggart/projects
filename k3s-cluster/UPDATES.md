# Daily maintenance

Provisioned hosts use the distribution's APT timers and
`unattended-upgrades`. Refresh package lists daily and install security and regular
updates from the supported OS release. Preserve security/ESM defaults. Ubuntu
also permits its current release's updates pocket; Raspberry Pi OS permits Debian
Trixie, Trixie updates/security and the Raspberry Pi Foundation Trixie repository.
The M2 worker uses Ubuntu 26.04 LTS (Resolute); its policy permits that installed
release's updates pocket without enabling a release migration.
Do not follow a moving `stable` alias into a new OS release or use `rpi-update`.

The explicit schedule uses Europe/London time, with up to five minutes of jitter:

| Host | Refresh | Upgrade |
| --- | --- | --- |
| k3s-cp-01 | 02:00 | 02:10 |
| k3s-cp-02 | 03:00 | 03:10 |
| k3s-cp-03 | 04:00 | 04:10 |
| k3s-worker-01 | 05:00 | 05:10 |
| Agent/GPU host | 06:00 | 06:10 |
| k3s-worker-02 | 07:00 | 07:10 |
| k3s-gpu-02 desktop worker | 09:00 | 09:10 |

Timers are persistent, so a missed run is caught up after boot. Catch-up runs can
overlap across hosts: a staggered schedule is not a cluster-wide maintenance lock.
APT-triggered automatic reboots are disabled. Kodi has a separate pending-request,
idle-player and peer-quorum guard around 04:00 with retries; see [Kodi](KODI.md).
Other hosts require controlled rolling maintenance. Critical service exclusions in needrestart reduce
uncoordinated restarts, but package post-install scripts may independently restart
services. Test rolling maintenance against the actual cluster before relying on
quorum availability during patching.

GPU/CUDA, Docker/containerd and K3s packages are excluded from unattended changes;
perform coordinated updates and reboot checks for these. Their new candidates
remain visible after daily APT refresh. Other third-party repositories are not
automatically added to the permitted origins. Snap refresh was already enabled on
the Ubuntu hosts, with four refresh windows daily.

Ubuntu's phased rollout remains enabled. A package can therefore have a newer
candidate while this host correctly defers it; distinguish phased regular updates
from failed or missing security updates. The daily job rechecks eligibility.

APT does not update applications inside containers, Python virtual environments,
standalone AI binaries or model files. Inventory those separately and use versioned
updates, application checks and rollback as services move onto K3s. Do not treat
current OS packages as proof that an AI application is current. No automatic AI
application deployment pipeline is installed by this OS maintenance step.

The configurator is [tools/os_updates.py](tools/os_updates.py). It takes a JSON
hour on stdin under root, writes dedicated drop-ins, validates APT configuration
and an unattended dry run, then queues the native upgrade service. Retain its
returned operational record, including previous configuration, only on NAS.
Native periodic stamps may defer a second same-day run. Verify package outcomes
separately; a queued job or successful dry run does not mean upgrades were installed.

Acceptance checks include enabled timers and valid next calendar times, effective
origins and reboot policy, actual completed upgrade status, remaining package
candidates, held packages, reboot requirements, failed units, SSH and application
health. Full host records live on NAS under `review/infrastructure/updates/`.

## Router maintenance

OPNsense uses its own firmware maintenance rather than the Linux APT policy.
The proposed default is a daily 04:30 job in the router's verified local timezone;
adjust the window for household use and other network-dependent maintenance.
In System > Settings > Cron, select **Automatic firmware update** and leave
**Parameters empty**. Keep System > Firmware > Settings on **Production**.
This job applies supported minor updates; do not add the special major-upgrade
parameter or change release trains automatically. The built-in job adds a random
delay of up to 25 minutes, so 04:30 is the beginning of a window rather than an
exact installation time.
[Cron commands](https://docs.opnsense.org/manual/settingsmenu.html#cron),
[production updates](https://docs.opnsense.org/manual/updates.html),
[26.7 cron action](https://github.com/opnsense/core/blob/stable/26.7/src/opnsense/service/conf/actions.d/actions_firmware.conf),
[minor-versus-major gate](https://github.com/opnsense/core/blob/stable/26.7/src/etc/rc.firmware.subr)

Minor updates can restart the router: base or kernel updates trigger a reboot.
The optional firmware **always reboot** setting also reboots after package changes,
but not after a check that changes no packages. This option helps ensure updated
daemon code is running; a package-only update does not generally restart every
affected service. Review that option against the agreed outage window before
enabling it. It is separate from creating the cron job, and no unconditional
daily reboot job is required. Internet access and the router's Tailscale service
are unavailable during a router restart.
[Update and reboot implementation](https://github.com/opnsense/core/blob/stable/26.7/src/opnsense/scripts/firmware/update.sh),
[upstream always-reboot rationale](https://github.com/opnsense/core/issues/6940)

Preserve and verify a full configuration backup on NAS before changing the
firmware policy. Check the saved cron command and parameters, timezone, next run,
firmware logs, installed version, LAN/DNS access and Tailscale reconnection after
maintenance. An enabled job establishes a schedule, not proof that a future
update succeeded. Major upgrades remain a separately reviewed maintenance task
with direct recovery access available. Actual configuration and acceptance
records remain NAS-only.

References: [Ubuntu automatic updates](https://ubuntu.com/server/docs/how-to/software/automatic-updates/),
[Raspberry Pi OS maintenance](https://www.raspberrypi.com/documentation/computers/os.html#manage-software-and-firmware-updates).
