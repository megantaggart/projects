# Bangle.js 2 preparation

The workstation wrappers now target the active Bluetooth Pi and derive its
interpreter and gateway from the scale collector unit. Gateway-scoped NAS storage
and the current Bluetooth process must be verified before an operation proceeds.
Defaults remain radio-free preflight/plan operations; an available advertisement
does not authorize pairing, prove firmware compatibility or indicate an installed
logger. See [the installation procedure](bangle2-install.md) for physical checks.

Logger, parser and capture behavior have synthetic regression coverage. Runtime
pairing, audit and installation evidence belongs only in NAS receipts; the
presence of these tools does not imply that a logger is installed or collecting.

## Capture path

`devices/bangle2/healthmon.boot.js` is an additive boot app intended to send
firmware health-summary events over Nordic UART to the NAS collector. Its
default mode is **live only**: it creates no new on-watch health data files.
Disconnected periods produce gaps. The session/sequence counters and reported
missed-event count make that limitation visible; reconnecting cannot recover
events that were never buffered.

The app requests the HRM under its own app ID for 60 seconds every ten minutes,
skipping requests while charging. These are initial engineering settings, with
battery life and measurement coverage still to establish on the actual watch.
The firmware supplies ten-minute health events. The logger keeps their complete
payload plus device epoch, sequence, firmware, battery and charging context.
These are original **summary messages**, not raw PPG waveforms or continuous
heart-rate samples. Movement remains a firmware counter; do not sum it or treat
it as steps, distance or energy.

No stream is sent unless the connection reports encryption and MITM protection.
In the default policy the app does not change Bluetooth security or create a passkey. Arrival setup
must establish a suitable bonded connection separately, with host pairing state
confined to NAS by the existing Bluetooth storage setup. Watch compatibility
with that policy remains to verify.

## Explicit stored-key proof policy

The default `bonded` policy requires all four live connected/encrypted/MITM/bonded
flags. A separately reviewed `stored-ltk-v1` policy handles firmware that reports
`bonded: false` after successfully reusing an authenticated stored key. It never
changes that reported flag to true or accepts cached host bond state as proof.

This mode requires matching NAS host/watch configuration and an exact trusted
host. The watch preserves the reviewed passkey/MITM options, disables new pairing
and requires encrypted UART. A receive-only Linux HCI monitor independently proves
a fresh connection encrypted using the exact current authenticated 128-bit NAS
key, with successful encryption and no new pairing. Drops, truncated records,
disconnects, key changes and client/identity mismatches revoke the proof.
The collector then authorizes that single watch connection; all data, clock and
acknowledgement APIs remain blocked until authorization. Reconnection requires
fresh proof. Offline buffering remains independent of this connection policy.

The named system reader starts as the ordinary account with only temporary
`CAP_NET_RAW` to open the receive-only monitor, then discards every capability
before reading private configuration or keys. Its zero-swap/core and NAS guards
remain mandatory. The old user reader must be disabled before starting this
reader. Installation and activation require exact source verification and NAS
rollback receipts; the presence of this implementation does not establish live
deployment or successful collection.

## Host integration

The parser and transport helpers perform no network, filesystem or radio operations:

- `healthdb.bangle_transport.command()` constructs only `info`, `list` and
  `read` calls; `write_chunks()` gives conservative 20-byte UART writes.
- `FrameDecoder` accepts fragmented notifications. Persist each notification to
  NAS **before** parsing it. Keep original bytes, receive times, connection
  events and failures there. Do not echo payloads or identifiers to the console.
- `parse_bangle(raw, collection_id=..., clock_evidence=...)` returns the existing
  `import_parsed` structure, including automatic-device/current provenance.
- A device-specific stream name belongs in NAS configuration. Session IDs are
  temporary RAM-generated event identities, not a device identity. Repeated
  downloads deduplicate by session/sequence/field; changed content with the same
  identity requires review.

`healthdb.bangle_capture` and `tools/check_bangle.py` provide the bounded host
check. The wrapper transfers code only to the active Bluetooth Pi,
`k3s-cp-03.home.arpa`, and returns a fixed status summary. All private profiles,
identifiers, notification bytes, receive clocks and review results remain on NAS.
Default invocation performs an idle preflight without discovery or connection.
The explicit discovery/capture modes select the NAS-profiled stable controller
identity and recheck its current adapter mapping. Capture additionally requires
an existing authenticated NAS bond. These modes never pair, install code or
change controller settings.

Capture subscribes to Nordic UART and validates a request-matched `info` reply
against the physically confirmed firmware/logger and authenticated link. It
uses awaited 20-byte command writes. A bounded queue flushes every notification
and its host receive clock to NAS before decoding. Overflow, storage failure,
unexpected replies and partial exports remain visible failures. One reconnect
is allowed by default, with fresh controller/bond checks. Each connection is
bounded to the configured capture duration; discovery and connection have their
own timeouts. No Ctrl-C, reset, clock writes or erase commands are sent.

```powershell
python tools/check_bangle.py
python tools/check_bangle.py --prepare-profile
# After the physical model, installed code, security and NAS profile are checked:
python tools/check_bangle.py --discover --scan-seconds 15
python tools/check_bangle.py --capture --capture-seconds 120 --reconnects 1
# After successful identification, allow a complete ten-minute summary period:
python tools/check_bangle.py --capture --capture-seconds 720 --reconnects 1
```

These commands are prepared, not run against a watch by this work. The check
never writes observations to the database. It writes an import-eligibility gate
and parsed review only on NAS; unverified clock, failed firmware/security checks
or parsing issues prevent eligibility. A short check may return
`idle_identified`: firmware health events arrive only every ten minutes, so
identifying the logger does not promise a reading inside a 30-second window.
Capture accepts up to 1200 seconds per connection. The twelve-minute arrival
check spans a complete nominal summary period; its SSH/worker deadline includes
the selected duration and permitted reconnect rather than stopping at two minutes.
Database import/backup integration and an unattended long-running service remain
separate steps after physical verification. Browser data exports and local
download folders are not part of this path.

The bounded capture checker alone does not acknowledge or delete synced files.
Use the version-2 automatic reader below for that lifecycle. A watch retains a
bounded byte count and at most 64 session files; exhausted storage stops buffering
and retains visible loss evidence rather than deleting unacknowledged readings.
Byte-complete exports never authorize deleting active logs.

## Automatic version-2 sync

`healthdb.bangle_sync` reconnects to the profiled radio/watch without pairing or
resetting Bluetooth. Its NAS profile requires explicit automatic-sync, temporary
backlog and clock-sync permissions, confirmed firmware and logger version, and
an authenticated gateway-scoped bond. The NAS-only app variant pins the selected
controller as the trusted host; the repository app keeps its live-only default.

Each cycle verifies host time synchronisation, corrects the watch clock through
the trusted authenticated channel, and starts a new logger session. Clock evidence
scopes UTC to that session; older uncertain timestamps remain unknown. The reader
exports only sealed logs, preserves and verifies full bytes on NAS, imports them
under the existing database writer lease, and flushes a receipt before sending an
exact-length/CRC acknowledgement. The watch can erase only that verified closed
log. Lost acknowledgements are retried without duplicating observations. Buffer
loss, partial transfers, clock failures and NAS outages remain visible failures.

```powershell
python tools/deploy_bangle_sync.py --preflight
python tools/deploy_bangle_sync.py --once
python tools/deploy_bangle_sync.py --install-service
```

The default operation is preflight. Persistent installation requires existing
user-service boot persistence and installs an ordinary-user service with zero
swap, disabled core dumps and private outputs confined to NAS. The service retries
when the watch returns; it heartbeats while waiting and never labels a failed
cycle successful. Live hardware acceptance is recorded only in NAS receipts.

The separate [secure installation procedure](bangle2-install.md) covers physical
watch Settings, NAS-backed authenticated pairing and byte-verified installation.
From the workstation, `python tools/install_bangle_remote.py` prepares its plan
without radio access. Actual `--pair` and `--install` remain explicit arrival
operations; the capture checker never installs code or pairs on its own.

`Pulse` is the best BPM from a ten-minute firmware period, with original
confidence and activity flags retained. It is not a period average. Zero BPM is
kept as source evidence and a visible issue, rather than inserted as a zero pulse.
Zero steps remain valid zero steps. Low-confidence positive BPM is preserved and
flagged rather than discarded. No clinical thresholds or diagnoses are applied.

## Clock and interval verification

The parser defaults to an unknown measurement time. The original watch epoch is
always retained. To enable UTC timestamps, supply a NAS-preserved clock check
keyed by session ID, with `verified: true`, a nonempty `evidence_id`,
`checked_at_utc`, `watch_epoch_ms`, explicit inclusive `first_seq`/`last_seq`
coverage and `max_skew_ms` (at most 60000). Compare the host UTC clock with an
`info` reply, accounting for request round-trip uncertainty. A check after capture
does not by itself prove the watch clock was correct throughout earlier data;
choose sequence coverage only when supported by setup/continuity evidence.

The parser never sets a clock or applies a calculated offset. An app reload or
clock discontinuity requires fresh evidence. Source times remain distinct from
host receive/import times. Verified timestamps identify summary-event receipt
on the watch; the exact sample instant and precise interval boundaries remain
unknown. Preserve those flags when displaying trends.

Choose evidence before an event's first database import. Re-importing an existing
stable event with different time/evidence intentionally causes the store's
conflict check; a later time repair needs an explicit audited correction, not a
silent parser setting change.

## Optional offline backlog

Temporary watch buffering is a separate storage choice, **disabled by default**.
Only after that choice is confirmed may a generic watch config enable
`backlog: true` in `hmon.config.json`. The prepared limit defaults to 256 KiB
across this app's logs, reserving free flash; storage exhaustion stops buffering
and is reported by `info`. Live streaming continues. Files are never overwritten
or automatically erased. No deletion API is provided.

`list` returns a snapshot length. Read that prefix in chunks of up to 256 bytes;
`ExportAssembler` rejects gaps/conflicting retries and ignores growth beyond
that captured length. Preserve partial transfers on NAS as incomplete evidence.
An active file's snapshot can end inside a line; the parser flags this and a later
complete source can supply it. Confirm receipt, parsing and backup before any
separately reviewed watch-file removal.

The checker sends export requests only with `--capture --export-backlog` and
`temporary_backlog_allowed: true` in the NAS profile. Export replies are matched
to their request IDs and exact filename/offset; completed source bytes are
flushed before review parsing. A deadline leaves a visible partial transfer on
NAS and never acknowledges deletion.

The standard **Health Tracking** app independently writes its own on-watch
history. That is not the same as this default live-only mode. Audit installed
apps before enabling collection; do not assume factory apps or another logging
widget meet the NAS-only preference. This app supplies its own HRM duty cycle and
does not require Health Tracking. An external-HRM override app would also change
the provenance; source remains flagged unverified until checked.

## Arrival checks

1. Identify the actual model, firmware, installed apps and security capabilities;
   preserve that inventory only on NAS. Review factory logging before collection.
2. Verify NAS-mounted Bluetooth pairing storage and exclusive collector access.
   Prepare an install plan for this exact code; installation is a separate action.
3. Establish secure UART operation, verify the UTC clock and record a session
   clock check. Confirm default capture produces no new watch health files.
4. During a short worn session, confirm health events, HRM duty cycling, confidence,
   battery/charging context and original byte retention on NAS. Compare rest and
   ordinary movement without treating the watch as a reference instrument.
5. Test disconnect/reconnect, host restart, app/clock change, out-of-range periods,
   missing NAS, duplicate capture/import and backup recovery. Confirm visible gaps
   and failures, with no local fallback. Measure daytime battery use before
   changing sampling settings. Decide separately whether offline buffering is
   acceptable before enabling or relying on it.

## Watch JavaScript compatibility

Node's JavaScript engine accepts syntax that Espruino 2v29 does not. Watch-side
validation uses separate length checks and simple character classes; counted
regular-expression quantifiers, optional groups and Unicode regex escapes are
not used. Function definitions must execute before their first call: do not rely
on Node-style function hoisting during logger initialization.

The Node logger tests enforce a conservative regex subset while checking the
buffer, trusted-host, clock and ACK behavior. For watch JavaScript changes, also
run the synthetic fixture using an actual Espruino development interpreter from
the matching firmware release:

```sh
python3 tools/check_bangle_logger_espruino.py --interpreter /path/to/espruino
```

`devices/bangle2/test_logger_espruino.js` mocks Storage, Bluetooth, sensors, time
and timers entirely in RAM. The runner inserts the current production logger;
it uses no NAS inputs, pairing keys, live readings or connected watch. This checks
the real parser and runtime, including address/file validation, ASCII frames,
CRC acknowledgement and trusted clock changes. It supplements physical firmware,
radio and flash-storage checks; it does not replace them.
[2v29 interpreter source](https://github.com/espruino/Espruino/tree/RELEASE_2V29),
[regular-expression limitations](https://www.espruino.com/Reference#RegExp)

## Official references

- [Bangle.js 2 reference](https://www.espruino.com/ReferenceBANGLEJS2): health/HRM
  events, confidence, app-specific HRM power, StorageFile and time APIs.
- [Health Tracking source and settings](https://github.com/espruino/BangleApps/tree/master/apps/health):
  automatic ten-minute records, sampling settings and independent device storage.
- [Espruino PC interfacing](https://www.espruino.com/Interfacing): Nordic UART
  characteristics, per-line echo suppression and chunked commands.
- [Bluetooth security](https://www.espruino.com/BLE%20Security): encryption,
  authenticated pairing and UART access policy.
- [Bleak scanner API](https://bleak.readthedocs.io/en/latest/api/scanner.html)
  and [client API](https://bleak.readthedocs.io/en/latest/api/client.html): BlueZ
  adapter options, explicit no-pair connection and notification/write APIs.

The implementation uses public APIs with synthetic host and interpreter checks.
Actual BLE access, watch app lifecycle, flash storage, radio range, battery cost
and sensor output remain physical-device checks.
