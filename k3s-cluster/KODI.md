# Kodi alongside the Pi control plane

Kodi is a native host application on `k3s-cp-02`, alongside its planned full K3s
server role. The Pi remains excluded from ordinary cluster application placement.
Use the Pi-compatible Kodi package from the Raspberry Pi OS repository and the
direct DRM/GBM fullscreen backend. This does not require a desktop or LibreELEC.

## Profile migration

Preserve the old player's complete source profile and consistent SQLite backups
on NAS before adapting a copy. Keep the old player available until the replacement
passes picture, sound, remote-control and media-playback acceptance.

The live, non-health Kodi profile, library databases and cache are local to the
Pi. Keeping live Kodi SQLite on SMB is not part of this design. Originals,
migration evidence and operational reports remain on NAS. All health records,
health device keys and health capture files retain their separate NAS-only rule.

Keep sources, library/watch history, keymaps and suitable preferences. Use
consistent database snapshots rather than assuming a copy of an active database
and journal is consistent. Let the new Kodi version perform its own schema
upgrade. Preserve original versions for rollback.

Remove old display/audio device identifiers and old service UUIDs. Use the new
hostname as Kodi's friendly name. Do not carry x86 native addons into the ARM
installation. Architecture-neutral addon code can be reviewed separately; private
addon authentication data and caches must not be copied blindly. Fresh web-remote
credentials belong in private runtime configuration, never in this repository.

## Startup and resource handling

The host service runs as a dedicated unprivileged `kodi-tv` user. Its launcher is
[tools/kodi_runtime.py](tools/kodi_runtime.py), installed on the host at
`/usr/local/libexec/kodi-tv-runtime.py`. A root-owned private configuration at
`/etc/kodi-tv/media-mounts.json` supplies the expected media mount paths and unit
names; it contains no passwords.

Startup waits and retries until a real HDMI connector is connected and all
required media mounts are readable, read-only network filesystems. An empty
underlying local directory is not accepted as available media. The launcher then
executes Kodi with `--windowing=gbm --fullscreen`.

Activate Kodi's dedicated virtual terminal when its service starts, and create
the corresponding local login session. Explicitly test this before moving the
Pi: starting a process on an inactive terminal alone does not establish that its
UI will be visible.

The service restarts after exit and records generic waiting state under
`/run/kodi-tv`. CPU/memory accounting, a lower scheduling weight and an increased
OOM score protect more important host duties. Any memory cap is an initial
budget, not proof that real playback fits alongside K3s; measure both together.

Use Kodi's **quit action (`0`)**, and restrict only the Kodi account's host power
actions. Do not pass `--standalone`: Kodi can change quit behaviour to host
shutdown in that mode. Cluster voters must not be powered off from the media UI.

## NAS and network recovery

Use a protected root-owned bootstrap credential only when explicitly authorised.
Its local host copy is a documented bootstrap exception, not permission to copy
health records or device keys onto the Pi. Keep the credential out of shell
arguments, console output, source control and general-user files.

The Kodi media mount is read-only, with `_netdev`, `nofail`,
`x-systemd.automount` and bounded mount timeouts. CIFS soft-failure and echo
settings bound failure detection; the kernel client performs session recovery.
Do not add unsupported durable/persistent-handle options without checking the NAS.

A separate `kodi-tv-media-guard.timer` runs the runtime helper's `guard` mode
periodically. It can restart an inactive automount and retry access after an
earlier failed mount. It does not bounce network interfaces or restart playback
just because media is temporarily unavailable. Kodi's startup launcher also
continues retrying rather than permanently failing when NAS is absent at boot.

Persist Ethernet DHCP/autoconnect with lower route metrics than WiFi for IPv4
and IPv6. Keep WiFi configured as fallback. Do not reapply or disconnect the
working WiFi connection while it is the only SSH route. Physical cable failover
needs a separate test after Ethernet is connected.

## Acceptance and evidence

Run the synthetic checks without contacting any host:

```powershell
python -m unittest discover -s k3s-cluster/tests -p test_kodi_runtime.py -v
```

They cover local-directory fallback rejection, wrong/writable mount rejection,
valid read-only network mounts and actual HDMI connector state.

Before physical relocation, verify the portable profile, SQLite integrity,
credential permissions, readable read-only media as the Kodi account, enabled
autostart/retry units and virtual-terminal activation. A controlled **Pi-only**
unmount/automount recovery test can establish those recovery mechanics without
stopping the NAS or old player. Keep its full report on NAS.

After relocation, verify fresh-boot startup, picture, audio, CEC, remote control,
real media playback, hardware decoding and memory headroom. Test network/NAS loss
and restoration during playback separately. A mount recovery test does not prove
that a failed stream automatically resumes at the same playback position.

## Blank-display diagnosis

Raspberry Pi OS Lite needs no desktop for native Kodi's DRM/GBM fullscreen mode.
First inspect the KMS driver, connector status, mode list, EDID bytes and bounded
display-related kernel messages. If the kernel reports both connectors
disconnected with no EDID or modes, the display-wait launcher intentionally has
not started Kodi; remote discovery will therefore also be unavailable.

A forced-mode diagnostic is a separate, reversible boot change. Preserve the
exact original single-line command line and its hash on NAS before changing one
connector's `video=` argument. Preserve all unrelated boot arguments, read back
the change and coordinate the reboot. Record the restoration procedure alongside
the original. Do not introduce a fake EDID or install a desktop to mask detection.

The current k3s-cp-02 test uses `video=HDMI-A-1:1920x1080@60D`; HDMI-A-1
maps to the board's HDMI0 port. It allowed Kodi 21.3 and the authenticated API to
start after one reboot. The user subsequently found that the case prevented the
micro-HDMI plug from seating fully. Reseating it restored the picture, including
after a reboot. The forced diagnostic remains installed; normal hotplug recovery,
audio, CEC and media playback still require separate acceptance.

The first media attempt stalled while the Pi also became unreachable over Wi-Fi.
After Ethernet was attached, SSH recovered and the wired default route had metric
100 versus Wi-Fi's 600. Memory pressure was absent in that snapshot. Reopen the
stalled stream and verify playback before attributing the failure to a codec.
The subsequent stall exposed an established SMB connection still bound to the
Wi-Fi address despite Ethernet taking the default route. Route preference alone
does not migrate an established TCP session. During a planned interface switch,
stop Kodi, reconnect its media mounts and verify that the NAS session uses the
wired address before resuming playback.
The media mount now uses `nosharesock` to avoid reusing the stale shared SMB
transport. After a clean remount, its NAS session was verified on Ethernet and
the user confirmed sustained playback was smooth. Wi-Fi remains configured as
fallback. A future live interface-loss test remains separate from this recovery.

While a forced `D` mode is active, a connector can report connected and Kodi/API
can run even with zero EDID bytes. This proves the forced software output path,
not physical hotplug recovery or a visible picture. The ordinary display-wait
check also sees that forced state. Keep picture, sound and CEC acceptance
separate, and record whether the forced diagnostic remains active or is rolled
back. See the [official KMS HDMI troubleshooting note](https://pip.raspberrypi.com/categories/685-app-notes-guides-whitepapers/documents/RP-004341-WP/Troubleshooting-KMS-HDMI-output.pdf).

## Maintenance reboots

`kodi-maintenance-reboot.timer` checks around 04:00 Europe/London and retries every
15 minutes. The root-only guard acts only for a standard pending reboot marker or
an explicit root request. It checks synchronized time, an empty active-player
list twice, and two distinct healthy peer etcd voters before requesting reboot.
API/configuration uncertainty defers the action. Four AM does not override playback.

The deployed check-only test deferred for actual playback and independently
verified both peers. No reboot was requested by that test. `reboot-notifier`
provides the standard package-update request marker. Credentials stay in protected
host configuration, never this repository. The generic runtime state is
`/run/kodi-tv/reboot-state.json`.

The guard is not a multi-node maintenance coordinator. Other hosts do not have
automatic reboot permission through this timer. Use controlled rolling maintenance
for K3s upgrades and keep checking quorum and DNS replicas after changes.

## Primary references

- [Raspberry Pi engineer's Trixie/DRM guidance](https://forums.raspberrypi.com/viewtopic.php?t=394799)
- [Kodi Raspberry Pi installation](https://kodi.wiki/view/HOW-TO:Install_Kodi_on_Raspberry_Pi)
- [Kodi power-state enum](https://github.com/xbmc/xbmc/blob/master/xbmc/powermanagement/PowerTypes.h)
- [Kodi standalone power behaviour](https://github.com/xbmc/xbmc/blob/master/xbmc/powermanagement/PowerManager.cpp)
