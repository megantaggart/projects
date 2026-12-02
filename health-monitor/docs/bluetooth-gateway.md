# Additional Bluetooth gateway

A replacement gateway uses its own controller and NAS-backed BlueZ state. It
does not inherit another controller's bond. The scale's existing application
key remains in the shared NAS profile and is not reprovisioned during migration.

`tools/prepare_bluetooth_gateway.py` runs under Linux/WSL with existing SSH keys.
It reads the authorised target sudo password from stdin. The explicitly approved
source NAS login is transferred only through encrypted SSH and memory, then
stored in a root-only host bootstrap credential file. Health storage is mounted
under `/mnt/nas/Health`; BlueZ receives only its dedicated NAS folder in its
private service namespace. There is no local fallback for health data or bonds.
The bootstrap is for a fresh host with no paired/connected Bluetooth devices.

Set `HEALTHDB_GATEWAY` to a validated gateway name for the new reader. Its scale
profile and live BlueZ receipt are read from `devices/gateways/<name>/`, and bonds
from `bluetooth-gateways/<name>/`. Unset it to preserve the original reader paths.
The optional `--host` and `--gateway` arguments on `check_withings.py` select that
host and profile. `--check-agent` does not scan or connect to the scale.

`tools/prepare_bluetooth_gateway_recovery.py` installs automounts and a 20-second
retry timer. Generic recovery code is local so it can run while NAS is absent.
It verifies actual network filesystems and a flushed write; on failure it stops
the reader and BlueZ before releasing scoped mounts. On return it remounts,
checks storage, starts BlueZ and refreshes the NAS receipt for the live process.
Its system service suppresses console/journal payloads; receipts stay on NAS.

The timer cannot start the collector until
`devices/gateways/<name>/collector-enabled.json` explicitly contains
`{"enabled": true}`. Leave that marker absent during preparation and pairing.
An activated ordinary-user collector retains its existing full-backlog download
and stable-record deduplication behaviour after reconnecting.

Cutover requires an operator-controlled physical setup window, preservation of
buffered readings, a verified new-controller bond and a successful normal capture.
Stop the previous reader for that window; after success disable it before enabling
the replacement, so a reboot cannot resurrect two active readers. Explicit
rollback restores the former reader. `deploy_withings_collector.py` accepts
`--sudo-password-stdin` for fresh hosts; it does not grant blanket passwordless
sudo. Its unprivileged wrapper consumes the password before probing sudo and
authenticates separately if required, so the installation receives only its JSON
payload even when sudo is cached or passwordless. The shared collector-status
path is intentional and requires exactly one
active reader. The dashboard continues to read that shared availability status.

Verify controlled mount loss and automatic restoration on the new host, NAS
unavailability without local writes, ordinary weigh-ins, idle/restart recovery
and coverage at the final location. A simulated mount-loss test does not prove
physical radio range or an actual NAS-server power outage.
