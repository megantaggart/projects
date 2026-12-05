# Data model and import decisions

## Source evidence comes first

Retain original reports/exports verbatim on NAS and keep their content hash,
original filename, import time and parser version. Archive each differing source
collection separately. Never overwrite one version with another or infer that a
newer file is automatically more complete.

Parsed observations retain exact analyte/metric labels, original values/units,
categories and comparison operators. Numerical bounds are stored separately from
exact numbers. A negative/trace/positive result is not an arithmetic scale. Missing
readings are absent, never zero.

Keep laboratory, home device, manually recorded history and camera estimates
distinguishable. Preserve method/device and whether a result is directly measured,
estimated, calculated or unknown. Do not relabel historical device haemoglobin or
haematocrit estimates as laboratory measurements.

Retain laboratory reference text/limits, report ID, specimen type, specimen date,
measurement date and report-issued date when provided. Each time retains its own
known precision and offset. Canonical metric names and unit conversions will be
separate versioned mappings; they never replace the original source fields.

## Reconciliation

The initial SQLite tables separate raw sources, named source locations, import
runs, observations, evidence links and visible parsing issues. Source collection
origin belongs in import metadata and is distinct from logical measurement stream.

Provenance uses independent fields so an old lab report pasted today can remain
both a laboratory result and historical data:

| Field | Meaning | Examples |
| --- | --- | --- |
| `source_kind` | Where the measurement originated | laboratory, home_measurement, urine_strip_camera |
| `acquisition_method` | How this project received it | historical_import, pasted_report, automatic_device, manual_entry |
| `source_system` | Original producing system | legacy_healthDBrd, named laboratory portal, health_monitor |
| `collection_id` | Preserved collection providing this copy | one archive snapshot, one report batch |
| `capture_era` | Historical evidence or collection through the current system | historical, current, unspecified |
| `review_state` | Transcription/reconciliation status | unreviewed, needs_review, source_checked |

Every observation retains measurement time independently of import time. Capture
era is never inferred from when a file was imported. Parsing issues force a batch
to `needs_review`; a clean parse remains `unreviewed`, without implying clinical
validation. The `observation_provenance` view exposes these fields with evidence
links. One observation may have evidence in more than one collection. Count
distinct observation IDs when reporting unique readings from that view.

Identical file hashes deduplicate raw storage. Within one logical source stream,
stable row identity preserves overlapping imports and legitimate repeated rows.
Different values, units, dates or comments remain separate until reviewed. Matching
timestamps alone do not establish duplicate measurements.

Future reconciliation records will link confirmed duplicates and superseded
observations with explicit reasons. Original evidence will remain intact. Queries
will exclude only reviewed duplicates/superseded records, not guessed matches.

Malformed rows remain visible and source-preserved. No generic reference range,
historic invented score or unverified unit conversion is imported as a fact.

## Storage boundary

### Wi-Fi radar collection

The MR60BHA2 collector uses the existing ESPHome native API through one K3s
replica. Its only data mount is the device's NAS live directory; the sensor does
not mount or write the NAS itself. Profiles select encrypted transport or
explicitly permitted factory plaintext LAN capture. An encrypted connection
never falls back to plaintext, and unauthenticated capture remains flagged.

Keep bounded raw API model journals before interpretation. These preserve the
API fields rather than claiming UART or protobuf wire-byte evidence. Publish
the last report per entity per host receipt minute in a daily SQLite snapshot,
with report counts and finite-value statistics as context. Preserve missing,
zero and nonfinite reports distinctly. Sensor measurement time, confidence and
target identity remain unknown unless supplied and verified; receipt time is
not substituted for measurement time. Radar rates remain estimates.

Daily shards avoid rewriting the main health database for a continuous stream.
They are not yet included in dashboard queries. Pending journals replay with
stable source hashes after interruption, preserving partial originals and
recording gaps. No local disk fallback is permitted.

A Kubernetes Lease and a lifetime cross-host NAS lock must both be held before
capture and publication. Revalidate ownership immediately before replacing a
database snapshot. Recover only this collector's stale daily writer locks while
both ownership checks hold, preserving prior lock evidence on NAS. Global
database locks and other collectors' locks are outside this recovery scope.

### Watch sync lifecycle

The planned automatic watch collector keeps a bounded temporary device backlog
only when the NAS profile permits it. It seals an active log before export, keeps
the complete original bytes on verified NAS storage, flushes and verifies them,
and records a durable receipt before acknowledging that exact sealed log. An
acknowledgement must match its immutable length and checksum; active, changed,
unverified or unrecognised files cannot be removed. Interrupted transfers retain
the watch copy, and retries use stable session/sequence identities.

Clock correction is separate from installation and requires an authenticated
watch link plus verified host time synchronisation. A clock change ends the old
logger session and starts a new one; a NAS clock receipt scopes trustworthy UTC
to the corresponding session and sequence range. Existing data with unverified
time stays preserved without guessed timestamps. Reconnection repeats the clock
and storage checks. Automatic readers share the radio without resetting it or
changing the scale reader's configuration.

Clock receipts retain the original watch epochs alongside measured host UTC and
monotonic request/reply intervals. They record offset bounds and uncertainty,
including Bluetooth delivery and durable NAS writes, rather than treating a
later host probe as the watch's sampling instant. Host clock steps and intervals
outside the 15-second policy bound stop verification. An accepted clock change
also records the new session's device-time lower bound, so its earlier start
record is not excluded by a later info sample. Failed sessions remain unanchored;
a later successful correction never supplies their missing clock evidence.

Watch arrival tools share the radio gateway's verified NAS storage boundary.
They select that gateway's Bluetooth receipt and bond directory, require the
receipt to identify the running BlueZ process, and preserve the watch's stricter
authenticated-LTK requirement. Another gateway's receipt or bond cannot authorize
the operation. Workstation wrappers send code only; private replies and watch
content remain on NAS, with swap and core dumps disabled during remote processing.

Connection establishment may need the saved passkey again even when the host
reports an existing bond. A short-lived default BlueZ agent is restricted to the
exact selected watch/controller path and rejects every foreign or unauthenticated
association. It reads the physically configured passkey only from protected NAS
state after the gateway, runtime and authenticated bond checks. Before negotiation
the exact selected bond/cache is preserved and read back on NAS. The agent is
removed after CCCD setup and the initial live authenticated UART proof, before
clock/history operations; a bounded metadata-only probe waits for a settling
bond without treating cached host state as proof. Its D-Bus owner is closed on
all exit paths. A shared operation lock serializes installer,
capture and sync, while a distinct agent lock protects temporary dispatch without
deadlocking an already locked sync operation. This mechanism calls no explicit
Pair, changes no radio setting and never substitutes saved flags for the live
encrypted, MITM-protected and bonded checks.

That is the default `bonded` policy. A separate explicit `stored-ltk-v1` policy
requires a receive-only HCI proof of fresh encryption with the exact authenticated
NAS key instead of relying on the firmware peer-manager's bonded flag. It retains
the actual flag, rejects new pairing and authorizes the watch API separately for
each proved connection. Neither mode permits unauthenticated or unencrypted data.
The alternative reader drops its temporary monitor-opening capability before
private reads; proof failure never falls back to the default reader or relaxed
security. See [the full policy](docs/bangle2.md#explicit-stored-key-proof-policy).

Only code, generic documentation and synthetic fixtures belong here. All originals,
parsed records, SQLite files, journals, backups, review reports and personal
handover notes belong on the NAS. The storage guard checks the network filesystem
and path confinement and refuses local fallback. SQLite runs entirely in memory;
commits are written as complete snapshots to a new NAS file, flushed, and atomically
renamed into place. SQLite never opens a live database or journal on the network
share. A NAS writer lease permits only one writer. Readers load the latest committed
snapshot into memory. Backups copy and verify a committed snapshot on the NAS.
A stale lease after a crashed writer requires review before removal.

Read-only dashboard replicas may receive only the project subtree using
`HEALTHDB_READONLY_DATA_ROOT`. That explicit directory must be absolute, existing,
normalized, nonsymlink, a verified network filesystem and kernel-mounted read-only.
Path confinement, network type and read-only status are rechecked at each use;
local or writable nested mounts are rejected. The broader source/archive guard
continues to require the full NAS Health root and is not opened up by this mode.
Normal collectors and writers retain their existing configuration and semantics.

Linux dashboard processes and their streaming relays disable dumpability using
`PR_SET_DUMPABLE=0` and verify `PR_GET_DUMPABLE=0` before reading private records.
The zero core-size resource limit remains an additional guard: Linux can ignore
that limit for piped core handlers. No host-wide core setting is changed. K3s
dashboard memory and relay memory are also guarded against local swap. See
[Linux core handling](https://man7.org/linux/man-pages/man5/core.5.html).

Parser corrections are explicit and auditable. A narrowly scoped Withings clock
validation repair can replace an unknown parsed timestamp only when its original
wire epoch is verified against a prior clock anchor and the actual advertisement
time. Every other observation field must match exactly. `observation_corrections`
retains the full before/after state, source foreign key and versioned reason;
original source bytes, wire values, epochs and evidence links remain unchanged.

## Shared dashboard measures

The additive display registry leaves the core observation schema and every raw
row intact. `dashboard_measures` defines stable, device-independent measure IDs,
standard display units and navigation categories. `measurement_mappings` links
each source measure type to its shared measure ID and a `unit_conversions` rule.
`dashboard_observations` exposes the raw observation ID and these links as a view.
A replacement device adds a mapping rather than changing the measurement's
meaning or duplicating its dashboard history. The additive tables retain core
schema-version-2 compatibility for collectors already running.

Conversion rules name an approved implementation and store exact rational scale
and offset parameters with a version. The display projection applies them to
values and reference bounds; original numbers, units, qualifiers, timestamps and
provenance remain unchanged. Mass and amount concentrations require separate
substance-specific rules and are not joined by a generic unit factor. Unknown
formulas are never evaluated. Bounded and categorical results remain distinct
from exact numbers, and values from different devices are not averaged together.

`dashboard_limits` retains configured chart ranges with their origin and source
reference. Compatible, unambiguous ranges can be carried over from the archived
dashboard configuration. Conflicting ranges remain disabled. A reading's own
laboratory interval takes precedence over a previous chart default. The UI shows
latest results, trends, range markers and date comparisons; source records and
review metadata remain available in the database rather than in its navigation.

`derived_measure_rules` defines approved, versioned calculations using shared
measure IDs; `derived_rule_sources` links preserved parameter sources by foreign
key. The BMI rule uses recorded weight and an unambiguous height from preserved
static metadata. Its results are calculated in the read-only projection and
retain the input observation ID. They never become additional raw observations.
Conflicting undated heights disable the rule rather than choosing one silently.

## Next increments

1. Inventory archived historical source collections and reconcile overlaps.
2. Inspect a supplied laboratory report, preserve it verbatim and validate the
   extraction before adding observations.
3. Integrate one device end to end with automatic capture, quality/context and
   verified backup, then add other devices incrementally.
4. Add deterministic summaries with window boundaries, coverage, sample count
   and calculation version. Build a local dashboard after the data path works.
