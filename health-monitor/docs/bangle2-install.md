# Bangle.js 2 secure arrival installation

Run the tools on the NAS radio agent after the physical gates below. Actual
firmware, source review, installation and acceptance evidence belongs on NAS;
this document describes the procedure rather than a particular watch's status.
It is separate from the collector described in [bangle2.md](bangle2.md).

The workstation wrappers target the current Bluetooth Pi, `k3s-cp-03.home.arpa`.
They derive the ordinary-user Python interpreter and gateway from the active
scale collector unit and fail if that runtime cannot be verified. Private work
runs in a user service with swap and core dumps disabled and Python dumpability
disabled before private inputs are read. The gateway-scoped NAS receipt must
match the running Bluetooth service; the retired gateway's receipt is not used.
This preparation does not restart or reconfigure the scale reader.

For approved temporary buffering and automatic clock sync, use
`--plan --profile-variant`, then the reviewed `--install --profile-variant`.
The installer creates a NAS-only source variant with a bounded backlog and the
selected controller pinned as its trusted host. The repository app remains
live-only. All three NAS profile permissions (temporary buffering, automatic
sync and clock sync) must be true; no second watch configuration file is written.

## What is installed

`tools/install_bangle.py` installs exactly one prepared file:
`devices/bangle2/healthmon.boot.js` as watch Storage file `healthmon.boot.js`.
No firmware, settings, bootloader, other apps or health history are overwritten.
The installer does not execute the new code, restart the watch, set its clock,
delete bonds or use an erase operation. Default invocation only prepares a NAS
plan; `--pair` and `--install` are separate explicit operations.

The original target, if present, is copied byte-for-byte to a new NAS installation
directory and flushed before any watch file is written. The requested source is
also preserved there. A unique non-boot staging file is uploaded in bounded
blocks; the host reads back and compares every byte, rechecks that the target
has not changed, writes the one target, then reads it back and compares it again.
The receipt includes source/prior SHA-256 hashes. Flash promotion is **not an
atomic transaction across power loss**. A failed write/readback stops with the
prior preserved; there is no automatic overwrite/rollback/retry of a damaged
target. The non-boot staging file is left for review rather than erased.

This follows documented [Storage read/write APIs](https://www.espruino.com/Reference#l_Storage_write),
including offset/size writes. The [official boot builder](https://github.com/espruino/BangleApps/blob/master/apps/boot/bootupdate.js)
includes `*.boot.js` files on normal watch loading. This tool does not rebuild
that generated boot file or call `load`, `eval`, `save`, `reset` or `eraseAll`.

## 1. Prepare NAS state without touching a watch

Use the prepared workstation wrapper to stage this code and the boot app on the
NAS radio host. Its private interpreter has Bleak and dbus-fast. The wrapper sends
code only and returns fixed status; it never downloads watch content. Do not run
an App Loader/IDE on a personal
computer, use browser Backup/Export, or copy watch files into local downloads.

```powershell
python tools/check_bangle.py --prepare-profile
python tools/install_bangle_remote.py --plan
```

Both commands above run from this code project on the workstation. The default
remote installer action is also plan-only. It creates/checks NAS
`Health/health-monitor/devices/bangle2/install-security.json` and writes
`install-plan.json`. It performs no Bluetooth discovery, connection or upload.
If Bluetooth's current NAS-backed key-storage receipt is invalid, stop here.
No local pairing directory or fallback is created.

The existing NAS `devices/bangle2/profile.json` holds the selected watch address,
stable controller address and physically confirmed model/firmware. Find candidate
identities with the prepared collector discovery command and review that NAS
inventory while physically identifying the watch. Do not guess from the device
name alone. Identifiers and passkeys belong only in these NAS files, never in
process arguments, shell history, chat or project files.

## 2. Physical watch security, before programming

Current official [Settings documentation](https://github.com/espruino/BangleApps/blob/master/apps/setting/README.md)
and [Settings source](https://github.com/espruino/BangleApps/blob/master/apps/setting/settings.js)
provide this sequence:

1. On the watch, enter the launcher, open **Settings**, then **Bluetooth**.
2. Set **BLE** on and **Programmable** on for this controlled installation window.
   Do not enable HID. Review **Privacy**: this initial profile expects the
   physically identified address; if privacy/random-address resolution is
   already enabled, stop and reconcile that identity on NAS rather than guessing
   or silently turning security/privacy features off.
3. Open **Passkey**, then set **Digit 1** through **Digit 6** to a private six-digit
   value. The current Settings implementation initially fills an absent passkey
   with a public default; replace it before leaving this menu. Record the actual
   chosen value only in NAS `install-security.json` as a six-character string,
   retaining any leading zero. Do not choose **Disable**.
4. Back out of Settings normally so its saved security configuration is applied.
   Do not use a firmware update, factory reset, recovery-menu pairing deletion,
   reset-settings operation or blanket app removal to establish this connection.
5. Physically record the firmware/model shown by the installed watch information
   app (**About** in the app launcher, separate from Settings). If this cannot be
   verified, keep the firmware confirmation pending and
   stop before installation; do not send a plaintext helper to obtain it.

Review factory-installed logging apps before installing the logger or
wearing/collecting. This review does not block authenticated pairing, which
changes the bond but reads no watch files or measurements. Existing Health
Tracking and other apps can independently store health data on the watch; the
new logger's live-only default does not disable them. Resolve that storage choice
on the watch before setting `factory_logging_reviewed` true. Do not delete their
existing history or use their browser download feature as part of this procedure.

In NAS `install-security.json`, set `physical_passkey_configured`,
`programmable_enabled_confirmed` and `factory_logging_reviewed` true only after
their respective checks. Pairing requires the first two; installation also
requires the logging review. Leave `installer_changes_allowed` false until the source/plan has
been reviewed. This document contains no actual passkey or device identity.

The [official security reference](https://www.espruino.com/BLE%20Security) distinguishes
passkey/MITM pairing from requiring encrypted UART access. The Settings boot code
applies passkey, display and MITM flags; that alone is not proof that every UART
connection is encrypted. The installer therefore never treats a successful
connection, a device name or `Paired=true` as sufficient security evidence.

## 3. Explicit NAS-backed authenticated pairing

Disconnect phone/browser/watch clients and keep the watch near the selected
radio. In the NAS watch profile, confirm its physical model and select the exact
stable controller and watch identities. Then, on the agent:

```powershell
python tools/install_bangle_remote.py --pair
```

This bounded operation discovers only the profiled target, rechecks controller
identity and registers its own **KeyboardOnly** application agent. It supplies
the physically configured passkey from NAS only to that exact watch path. It
rejects Just Works/numeric-confirmation/legacy PIN requests and never requests
global default-agent status. BlueZ's documented
[Agent](https://github.com/bluez/bluez/blob/master/doc/org.bluez.Agent.rst),
[AgentManager](https://github.com/bluez/bluez/blob/master/doc/org.bluez.AgentManager.rst)
and [Device.Pair](https://github.com/bluez/bluez/blob/master/doc/org.bluez.Device.rst)
APIs provide this application-specific pairing route.

Success requires a controller-scoped LongTermKey with `Authenticated=1` in the
NAS-backed BlueZ storage. A bare `Paired=true` result is not accepted. The temporary
agent is removed and its connection disconnected after the attempt. Nothing is
copied from another radio. If an unauthenticated old pairing already exists, the
tool stops; it does not forget either side or downgrade to make pairing succeed.
Review that selected bond separately. If the actual firmware requests an
unsupported association model, stop and retain the NAS failure record.

The passkey is not printed or put in process arguments. Keep the physically
configured value in the protected NAS security profile while automatic reconnect
is enabled: a connection may request authenticated passkey entry even when BlueZ
already reports a saved bond. Do not turn the watch passkey off as cleanup.

For default-policy connections, `healthdb.bangle_agent` preserves and verifies the exact
selected bond/cache bytes on NAS before negotiation. It registers an exact-watch
`KeyboardOnly` agent as BlueZ's temporary default through `connect()`, notification
setup and the first live UART security proof. A fixed metadata-only probe may
wait up to 15 seconds for bonded proof to settle; no history or clock operation
starts before all four live flags are true. The agent is then released.
BlueZ uses the default agent for Connect-triggered authentication; the separate
explicit Pair operation above retains its application-specific agent. Foreign
device paths, Just Works, legacy PINs and unsolicited service authorisations are
rejected. Unregistering or closing the agent's D-Bus connection restores BlueZ's
preceding default; no controller setting or bond is erased or changed by the
helper. Another active Bluetooth peer defers the attempt rather than disrupting
it. The installer, capture and automatic sync share one operation lock; a
separate short agent lock avoids nested locking during sync. Existing selected
watch links can be attached and recovered after a reader crash. Saved host flags
never replace the later live encrypted, MITM-protected and bonded UART checks.

## 4. Explicit one-file upload and exact verification

Before installation, `--audit` performs a bounded authenticated read of board,
firmware, installed app metadata and health-app settings. It archives the replies
on NAS without installing, starting or deleting code, changing settings or reading
measurement histories. A successful audit is evidence for reviewing the actual
bootloader and logging apps, rather than a substitute for that review.

Review the code hash/size in the NAS install plan and keep the watch charged.
Confirm the installed official Bootloader's normal loading path before setting
`official_bootloader_reviewed` true in the NAS security profile. A custom or
unidentified bootloader is a stop condition. Set `installer_changes_allowed`
true only for this reviewed operation. Confirm `confirmed_firmware` in the watch
profile, then run from the workstation:

```powershell
python tools/install_bangle_remote.py --install
```

The wrapper selects the prepared code snapshot. The underlying agent installer
also accepts a generic NAS `--source` path to the reviewed `healthmon.boot.js`;
it cannot select another destination filename. The command
line contains no address, serial number or passkey. Limits are 16 KiB new code,
32 KiB prior code, 128-byte Storage blocks, 20-byte awaited UART writes and a
600-second installation deadline plus bounded cleanup. Audit and pairing retain
their 180-second operation limits. The longer installation bound allows for
Bluetooth transfer and durable NAS readbacks without skipping either check.
Insufficient flash, an
unexpected response, a changed target, NAS failure or a byte mismatch stops the
operation. Notification bytes and clocks are flushed to NAS before decoding.

Under the default policy, before reading even the prior app, the installer asks only for model, firmware
and active [NRF security status](https://www.espruino.com/Reference#l_NRF_getSecurityStatus).
It requires `connected`, `encrypted`, `mitm_protected` and `bonded`, plus exact
firmware/model agreement. Every later Storage request repeats the watch-side
security guard. If the authenticated bond does not produce an authenticated,
encrypted live UART connection on this firmware, stop; this implementation does
not send speculative security/bootstrap commands to repair it.

Replies use the documented [per-line echo suppression/Nordic UART interface](https://www.espruino.com/Interfacing).
The terminal returns fixed status only. Prior bytes, source bytes, raw replies,
controller/device identities and receipts stay in NAS
`devices/bangle2/installations/<generic-run-id>/`. The normal success status is
`installed_verified_not_started`; an identical existing target yields
`already_installed_verified` without another watch write.

Keep the watch unchanged if installation fails. The NAS prior file and receipt
are the recovery evidence; do not rerun arbitrary erase or reset recipes. A
target-specific restore is a separately reviewed write using those exact prior
bytes. No general restore/erase command is provided by this bounded installer.

### Bond recovery is separate maintenance

A cached BlueZ `Paired`/`Bonded` property or a resolved bonding promise does not
replace the four live watch flags. Preserve request timing, target connection
transitions and any SMP failure on NAS before retrying. BlueZ default-agent
registration can temporarily enable adapter pairability; verify both its D-Bus
property and the kernel bonding state after the scoped agent is removed.

The Nordic [Peer Manager security request](https://docs.nordicsemi.com/r/bundle/nrf5_sdk_v15.0.0/page/group_peer_manager.html)
lets a peripheral request security, while the central decides whether to reuse
encryption or pair. Repeating `NRF.startBonding(true)` is not a reliable way to
replace a stale host bond. A host registration replacement needs a separate,
identity-bound recovery plan: immutable NAS copies and readbacks of the complete
selected key/cache files, one recorded target operation, authenticated passkey
pairing and a new four-flag reconnect. Retain all other peers and watch history.
If recovery fails, keep the evidence and report it. Never copy key files back
under a running BlueZ process; a rollback requires a controlled BlueZ stop and
restart, which also interrupts other readers on that host.

### Explicit stored-key transition

The [stored-key proof policy](bangle2.md#explicit-stored-key-proof-policy) is a
separately reviewed option. It preserves the watch's actual `bonded` diagnostic;
it never treats three flags or a cached BlueZ property as sufficient proof. The
ordinary remote installer remains on its four-flag default. Explicit maintenance
uses a complete immutable NAS code snapshot and `--stored-key-proof` with the
reviewed monitor startup below; the default workstation wrapper does not grant
that capability.

Prepare a NAS plan containing exact prior profile/security/unit bytes and
enabled state, raw logger source and configured source hashes, the proposed
profile/security, the distinct system-unit candidate and rollback steps. Preserve
the raw ASCII source bytes without newline normalization. The private profile
selects `security_proof_mode: "stored-ltk-v1"`; the configured watch source must
select the matching mode, require `lockPairing`, and preserve the complete
reviewed security options while setting `pair:false` and `encryptUart:true`.
Compare those options and the protected passkey to the current watch settings
over an independently proved maintenance connection before writing.

Open only Linux's HCI MONITOR channel with startup `CAP_NET_RAW` on an ordinary
account, then irreversibly clear effective, permitted, inheritable and ambient
capabilities and verify `NoNewPrivileges` before reading private profiles or
keys. A successful bind uses the exact MONITOR sockaddr with `HCI_DEV_NONE`;
kernel socket family/type/protocol checks verify the socket kind. Linux
`getsockname` can return `EBADFD` for this device-independent channel, so it is not
a channel test. No RAW, USER, CONTROL or transmit route is opened. Every retained
selected-adapter record reaches flushed NAS storage before proof decoding.
Between automatic attempts, the monitor discards bounded batches of unarmed
records at one-second intervals so old idle traffic cannot exhaust the next
fresh-connection cutoff. It consumes no armed proof traffic through this route;
active overflow, dropped records and truncated coverage still revoke proof.

First run a read-only preflight. It must establish a fresh exact-key connection,
verify current settings and installed source, and measure several guarded UART
reads. Record a conservative bounded maintenance deadline in the NAS plan; the
default 600-second installer deadline remains unchanged. The explicit installer
accepts one printable REPL line with a leading echo-suppression byte and one final
LF. It performs full controller/key verification before the first chunk,
immediately before the terminating chunk and after the reply. Intermediate chunks
still drain durable HCI events and verify the same client and live security.
Embedded line endings or terminal controls are rejected before transmission.

Stop and disable only the owned prior user reader. Record a one-shot intent
before the existing byte-verified one-file installer writes the candidate. Keep
any incomplete staging file and both NAS source variants for reconciliation.
Publish the matching NAS profile/security only after the installed target has
passed its recorded integrity verification. If normal activation is separately authorised, preserve
its own intent before one guarded native `load()` equivalent to Settings Back.
A lost reply requires fresh read-only reconciliation; it does not permit an
automatic second activation. Watch histories remain intact throughout.

If a long transfer is deliberately cancelled after staging, signal only the
identified commissioning process and wait for its terminal NAS cancellation
receipt, process exit and operation-lock release. Preserve the existing stage
and source originals. A separate read-only reconciliation uses a fresh proved
connection to inspect bounded target/stage lengths and native SHA-256 hashes.
It sends no write or load command.

A separately reviewed completion can avoid repeating the upload. It records a
new one-shot intent, then rechecks model, firmware, native loader and both hashes
inside one guarded RPC. If the target already equals the approved candidate, it
does not write it. Otherwise, it writes only when the target still equals the
immutable prior and the complete stage equals the approved candidate. It then
verifies the installed length and native SHA-256 before publishing the exact
proposed NAS profile/security. Any unknown target or changed stage stops the
operation. Normal activation is permitted only when no earlier reload intent
exists. Receipts explicitly distinguish `authenticated_native_sha256` from full
byte readback and set `full_byte_readback_performed:false` for this path. The
original default installer's byte-for-byte checks are unchanged.

Before publishing the distinct `health-monitor-bangle-stored-key.service`, obtain
a fresh activation receipt confirming source/hash, current boot cache, the
selected proof mode, pairing lock, per-connection API authorization and the stock
logger's reviewed state. Verify the receipt hash and plan/version binding.
Publish only the reviewed system-unit bytes without overwriting an existing
unit. Verify the old user reader is disabled with no PID, the new process uses
the ordinary account with zero remaining capabilities, and only one reader owns
the operation. Its writable paths are the verified NAS data root and the private
volatile directory used for empty operational lock files; code stays read-only.

Acceptance requires a durable NAS sync with exact acknowledgement and a second
fresh automatic connection, in addition to the earlier parser/health-event
evidence. Check timestamp handling and deduplication without inventing clock
anchors for older sessions. Keep the existing `sync-status.json` interface and
update any private observer's exact unit reference. Preserved monthly stock
files still require separate decoding and reconciliation before they can be
described as imported database history.

A host-only collector fix uses a new immutable code directory and a separate
owned-unit upgrade plan. Preserve the exact prior unit, code reference,
profile/security and approved watch source. Acquire the idle operation lock
before stopping the one named reader, verify the expected prior unit bytes,
publish the reviewed unit and release the lock before starting it. Keep watch
source, keys and profile unchanged. Verify an automatic NAS sync and a second
fresh connection across the normal idle interval after that host publication.

## 5. User-controlled activation and collector verification

After the exact installed bytes have been confirmed, open **Settings** on the
watch, back out to its main Settings menu and choose that menu's **Back** item.
The [official Settings handler](https://github.com/espruino/BangleApps/blob/master/apps/setting/settings.js)
calls the normal no-argument `load()`, rather than a fast clock transition. This
restarts the interpreter's saved program without a firmware reset. This physical
action is separate from the installer, which sends no load/reset command.

For the [official Bootloader](https://github.com/espruino/BangleApps/blob/master/apps/boot/metadata.json),
`.boot0` checks a hash covering installed `.js` filenames/locations plus
settings/firmware checks. A newly written `healthmon.boot.js` changes that hash;
the [boot builder](https://github.com/espruino/BangleApps/blob/master/apps/boot/bootupdate.js)
rebuilds `.boot0` from files matching `\.boot\.js$`. It does **not** require an app
`.info` file for boot-script discovery. The watch's own boot builder writes its
generated cache during this normal load; the installer does not overwrite that
cache or other app files. A fast clock change alone may bypass this path and is
not the activation instruction. If the installed bootloader does not implement
this mechanism, or the physical action does not expose the new logger, stop and
review that firmware/bootloader on NAS; do not assume successful installation
means activation succeeded or force evaluation as a workaround.

Record the actual logger/firmware confirmation on NAS, then use the collector's
discovery/capture checks from [bangle2.md](bangle2.md). Verify an authenticated
request-matched `info` reply and the mode selected by the reviewed NAS plan:
`live_only` for the repository default, or `bounded_backlog_and_live` for the
explicitly approved profile variant. The live-only mode must create no new
health files; the profile variant must report the approved capacity and a
configured trusted host. Verify actual UTC clock evidence separately. A short check
can identify the app without observing a ten-minute health event. Installation
does not approve database import, enable a background service, validate the HRM
or authorise watch buffering. Keep Programmable available only as required by the
current UART collector; turning it off can disable this console protocol and
requires a separately designed collector route.

## 6. Preserve stock history before replacing its logger

The separate stock tool defaults to a plan without radio access. Its explicit
archive action preserves the installed Health and boot-updater sources, app
metadata, optional Health settings and bounded monthly `health-YYYY-M.raw` files:

```powershell
python tools/bangle_stock_remote.py --archive
```

It reads each original twice, flushes both versions to NAS and verifies their
readback. Monthly files can change in place, so unequal bytes or changed lengths
mark the archive unstable; both versions remain preserved. Even matching reads
are not a frozen device snapshot. Archiving does not decode history or import it
into the database. Review the actual boot source against the official firmware
and app implementation before approving any replacement.

After an accepted replacement has completed at least one NAS import and exact
acknowledgement, a separate `--disable` action may replace only `health.boot.js`
with a reviewed no-op. It requires the private NAS approval, stable original
archive, actual boot-source hashes, replacement source readback, authenticated
link and verified clock/import receipts. It never removes history or changes
app metadata. Unexpected current bytes stop the write. A lost reply leaves a NAS
intent for explicit recovery; an unexplained no-op is not accepted as success.

The disabled file needs the normal Settings **Back** activation described above
to stop handlers already loaded in memory. `--check` verifies the boot file
only, and reports if another writer such as App Loader restores it; it does not
automatically rewrite the file or prove that old handlers have stopped. Keep the
preserved original on NAS for a separately reviewed restoration if needed.

Synthetic verification only:

```sh
python3 -m unittest discover -s tests -p test_bangle_install.py -v
```
