# Health Monitor

The MR60BHA2 Wi-Fi collector uses the sensor's existing ESPHome API firmware.
One small K3s Deployment subscribes to its bound entities and writes to a
device-scoped NAS mount. It needs no incoming endpoint, firmware build or NFS
server change. The factory LAN transport is explicitly marked unauthenticated;
encrypted profiles never fall back to plaintext.

Raw API model reports are flushed to NAS before compact per-minute summaries
are published in daily SQLite snapshot shards. These preserve receipt time,
units, source references and estimate/quality flags. Unknown sensor time and
target identity remain unknown. There is no local data fallback.

Automatic takeover requires two verified application hosts, a cross-host NAS
lock test, a Kubernetes Lease and a lifetime NAS lock. A replacement recovers
pending NAS journals before subscribing. Network or NAS interruptions can leave
capture gaps; rescheduling cannot recover reports the sensor did not retain.
The collector's daily shards are separate from the main dashboard database.

The collector is deployed with live NAS capture and a controlled move between
two application hosts verified. Dashboard integration remains pending. This
checks pod relocation, not a physical host failure or a full NAS outage. Detailed
acceptance evidence and deployment inputs remain on NAS.

The container requests 10 millicores and 64 MiB RAM, with limits of 500
millicores and 256 MiB. Readiness requires current ownership and recent capture
progress; a stalled worker also fails the liveness check. Reconnection preserves
pending journals and deduplicates recovered imports.

A new personal measurement project, with code here and all real records on the NAS.
The historical application is an archived source of old data. Its GUI, report
generator, integrations and formulas are not part of this project.

## Locations

| Purpose | Location |
| --- | --- |
| Code and synthetic tests | `C:\github\projects\health-monitor` |
| Data root on Windows | `N:\Health\health-monitor` |
| Data root on the agent box | `/mnt/nas/Health/health-monitor` |
| Preserved historical systems | `N:\Health\Archive` |

Use WSL SSH to `megan@agent.home.arpa` for NAS operations. The agent's NAS mount
must be verified before reading or writing records. Unavailable NAS storage is an
error; there is no local data fallback. Private GitHub repositories are also
prohibited destinations for real records.

A read-only dashboard can instead set `HEALTHDB_READONLY_DATA_ROOT` to the exact
project directory on a scoped NAS mount. The directory must already exist, have
no symlink redirection, and pass both network-filesystem and kernel read-only
checks. Every requested path stays confined to that directory and is checked
again, including nested mounts. This mode does not grant access to the parent
Health/archive tree. General imports retain `HEALTHDB_NAS_ROOT`. The radar
container instead sets `HEALTHDB_WRITABLE_DATA_ROOT` to its existing,
nonsymlink device directory on an actual network filesystem. This mode confines
reads and writes to that directory and cannot be combined with read-only mode.

## Initial foundation

`healthdb` provides source-preserving SQLite imports, original input retention,
explicit timestamp precision, category/bound preservation, atomic per-file
imports and consistent backup. Its conservative CSV adapter is only for importing
historical files. Device collectors and a dashboard will be built incrementally.

The schema and reconciliation approach are described in [DESIGN.md](DESIGN.md).
Use Python 3.11+; this foundation uses only the standard library.

```powershell
python -m unittest discover -s tests -v
python tools/agent.py --verify init
python tools/agent.py status
```

`tools/agent.py` streams a whitelisted code snapshot to the NAS and runs the CLI
on the agent through WSL SSH. It never downloads health payloads. Pass NAS paths
for inputs, database, backups and diagnostics. Never run the archived
application to regenerate health reports. Synthetic JSON in `examples/` is only a
format demonstration, and must never be mixed into the real database.

## Provenance and source review

Measurement origin, arrival method, source system/collection, historical versus
current capture, and review state are separate fields. A laboratory report pasted
today can retain its historical specimen date and laboratory origin. Import time
never replaces measurement time. See the field definitions in DESIGN.md.

`register-source` retains an original and tags it `source_only` when extraction or
timestamp mapping is pending. `compare-workbooks` checks historical workbooks
against preserved CSV sources and writes its full comparison only to a NAS review
file. Likely duplicates and ambiguous matches are held for review; the comparison
command never adds worksheet readings as new observations or modifies workbooks.
Formula values are source evidence, never executed. No unit conversion is used
for matching. Source abbreviations and inferred aliases remain explicitly flagged.

## Health dashboard

Linux dashboard startup disables process dumpability with `PR_SET_DUMPABLE=0`
and verifies it before reading records, alongside a zero core-size limit. Linux
can ignore that size limit when core dumps use a piped handler, so the limit alone
is insufficient. These guards do not change host-wide core settings. See
[Linux core handling](https://man7.org/linux/man-pages/man5/core.5.html).

The local dashboard opens on Summary, with Alerts below it in the navigation.
Measurements are grouped by category in an expandable tree. A shared measure has
one combined history across devices, using its configured standard display unit.
All-time, recent-month and individual-year filters can be used with timeline,
year-comparison or month-comparison plots. Recorded ranges appear as bands and
high/low markers; readings without a range are not treated as confirmed normal.

The registry tables and conversion rules are documented in DESIGN.md. Originals
and source-specific records remain intact. BMI can be calculated in the display
layer from weight and one unambiguous preserved height, with a versioned rule and
source links. Calculated BMI is not inserted as a fabricated device reading.

```powershell
node --test tests/dashboard_frontend.cjs
python tools/prepare_dashboard_measures.py
```

The original dashboard address now serves the read-only K3s service through a
LAN-only streaming relay. Two replicas read the scoped NAS project directory;
Linux dumpability and swap guards run before records are read. The relay has no
disk cache, clinical logs or Kubernetes API-server data path. Deployment and
recovery details are in the [cluster service plan](../k3s-cluster/service-templates/README.md).

The superseded Docker container is retained stopped with automatic restart
disabled. `tools/deploy_dashboard.py` is rollback-only and refuses a normal
invocation; `--legacy-docker-rollback` also requires the primary K3s relay to have
been stopped through a reviewed rollback. Normal updates use the K3s code image
and deployment rather than reactivating that container.

## Bluetooth setup

Bangle arrival checks use the current Bluetooth Pi rather than the retired
ShackUbu reader. The remote wrappers select the interpreter and gateway from
the running scale collector's unit, keep private processing in a protected
Linux process, and verify that gateway's NAS-backed Bluetooth receipt. The
default check remains an idle preflight; pairing and watch installation remain
separate operations with physical watch confirmations.

Watch reconnects retain the known passkey only in the NAS security profile.
During connection establishment a temporary exact-watch agent answers that
passkey, rejects other devices and unauthenticated association methods, then
unregisters before UART data is accessed. The selected bond/cache is backed up
and verified on NAS first. Installer, capture and sync serialize complete watch
operations without resetting either radio. The default policy requires all live
encrypted/MITM/bonded checks. The explicitly reviewed `stored-ltk-v1` alternative
requires independent proof that each fresh connection reused the exact authenticated
NAS key, plus watch-side per-connection authorization; it preserves the actual
reported bonded flag. See [the policy](docs/bangle2.md#explicit-stored-key-proof-policy)
and [the installation procedure](docs/bangle2-install.md).

Preparation for additional devices, the USB radio swap and a new strip-reader
optical bench is in [docs/device-arrivals.md](docs/device-arrivals.md). These
tools retain raw evidence on NAS and require physical acceptance before enabling
new automatic sensors. Prototype CAD is under `hardware/strip-reader/`.

The collector uses a dedicated NAS folder, `health-monitor/bluetooth`, mounted at
`/mnt/healthbluetooth`. BlueZ sees that folder as `/var/lib/bluetooth`; its service
namespace hides the broader `/mnt/nas` mount. The service retains its existing
user and D-Bus policy. A startup check requires an actual network filesystem,
the expected bind mount, and a successful flushed write. Missing NAS storage
prevents startup rather than creating local pairing files.

`tools/prepare_bluetooth_storage.py` prepares this folder-only mount using the
existing NAS credential file, preserves prior configuration on NAS, verifies the
running service's mount and rolls back failed setup. `tools/check_withings.py`
uploads collector code and keeps radio identifiers, replies and diagnostics on
NAS. Its temporary LE-only mode refuses to run while another Bluetooth device is
connected and restores the original controller settings afterward.

```powershell
python tools/check_withings.py --check-agent --scan-seconds 1
python tools/check_withings.py --allow-pairing --low-energy --complete-setup --scan-seconds 120
```

The setup reader checks that a bond key was actually saved on NAS before
acknowledging setup. It preserves raw stored readings before clock changes or
sync acknowledgements, confirms Wi-Fi is disabled, sets the clock to UTC and
finishes the setup exchange. It never deletes readings, resets the scale or calls
a cloud API. The separate `--provision-local-key` option sets a newly generated
NAS-only application key during a physical setup window; it preserves stored
readings first and reuses that exact key on retries. Normal sessions verify the
scale's reciprocal challenge response before reading measurements. No old
credentials are searched or imported. The weight adapter retains the integer,
exponent, user metadata and original frames, and imports exact decimal kilograms.
Timestamps require a prior verified UTC clock setup; unverified times remain
unknown. Stable device record IDs deduplicate repeated downloads without merging
distinct weigh-ins. The default hello
diagnostic does not complete setup and can leave the scale showing “Setup failed.”

After local provisioning and a verified normal capture, deploy the automatic
ordinary-user collector with `python tools/deploy_withings_collector.py`.
It uses an immutable NAS code snapshot, starts on boot, listens with normal
Bluetooth settings and imports completed captures with NAS backups. It does not
pair, change controller modes or delete readings. Status and errors stay on NAS
in `devices/withings-collector-status.json`. Discovery is continuous, with a NAS
heartbeat and a supervisor that restarts a stalled worker. Failed sync status
remains visible until a complete download and database import succeed. After
repeated failures, bounded adapter power recovery is attempted using existing
permissions, only if no unrelated Bluetooth device is connected; controller
modes and pairing keys remain intact. Adapter USB autosuspend is disabled by a
device-specific host rule. The dashboard shows reader availability and last sync.

If the final status file is missing after an interrupted NAS publication, startup
recovers the valid pending JSON object and preserves failures and extra fields.
Corrupt status is refused rather than replaced with a healthy default. A stale
CIFS metadata entry cannot prevent this recovery: filesystem verification retries
the parent only for a missing name, while network-mount checks remain required.

Every connection retrieves the full buffered list and checks its declared count.
The complete response must be flushed to NAS before sync acknowledgement. Durable
downloads are imported even if acknowledgement subsequently disconnects. Stable
record IDs prevent old readings from being duplicated. A sleeping scale must wake
before reconnection can occur; no software can retrieve it while its radio is off.
`python tools/agent.py import-withings` also reconciles
completed NAS captures explicitly. Body-composition profile setup is separate
from weight collection; an unrecognised device user remains flagged in the data.
