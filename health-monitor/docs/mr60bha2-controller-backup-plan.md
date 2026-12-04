# Original controller backup: prepared route

This procedure separates controller enumeration and metadata probing from a later
explicitly authorized original-flash backup. No flash/eFuse write or erase operation is included.
The separate XIAO upload socket must be used; the enclosure socket is power only.

## Public software requirements

- Windows usbipd 5.3 supports `bind`, `attach` and `detach` with the public
  `--hardware-id VID:PID` selector. `attach --wsl Ubuntu-24.04` is supported.
  Sharing requires administrator rights; attachment does not. Use no `--force`,
  automatic attachment or broad `--all` option.
- Require an ordinary WSL Ubuntu-24.04 user, user systemd and cgroup v2.
- Use `~/.venvs/mr60bha2-flash-tools` for pinned stable `esptool==5.7.0` and
  `asyncssh==2.24.2`. Verify their imports/interfaces before device operations.
  Public dependency installation must use no pip cache or private package index.
- `tools/prepare_radar_flash_tools.py` checks this public environment without
  importing USB enumeration helpers or contacting hardware. `--prepare` installs
  the pinned public dependencies; neither mode has a device operation option.

## Next gates, in order

1. Root first confirms Windows enumeration of the internal XIAO socket. Preserve
   its complete inventory privately on NAS. Require exactly one confirmed matching
   controller. Use the public VID:PID selector if unambiguous; never guess a bus
   ID or print the unique serial. Capture usbipd output directly to protected NAS
   diagnostics, because it can include the actual bus ID.
2. After root accepts this plan, share/attach that one device to WSL. Keep full
   USB/serial inventory on NAS. Select the exact serial device inside protected
   Python, using the preserved identity; pass no unique serial/bus ID on argv.
   An ordinary user must have access through the narrowly scoped device/group
   permissions. Do not run esptool as root or broaden all USB permissions.
3. Start a WSL ordinary-user transient unit with `MemorySwapMax=0`, zero core
   limit and `NoNewPrivileges=yes`. Before any private identity or device bytes,
   disable dumpability with `PR_SET_DUMPABLE=0`, verify it, verify the current
   cgroup's swap maximum/current are zero, and disable Python bytecode writes.
4. Open a host-key-checked SSH connection to the agent from the same protected
   Python process using AsyncSSH. Do not disable known-host checks, use SCP,
   forwarding, temporary files or a local/DrvFS mount. Launch an ordinary-user
   protected NAS writer with the same swap/core/dumpability guards and the existing
   `healthdb.storage` network-filesystem/path guard. Require a flushed/read-back
   NAS readiness receipt before opening the serial device. Any failure stops;
   there is no local fallback.
5. Perform a separate metadata probe first. Require an explicitly reviewed reset
   mode, bounded attempts, no protocol tracing and a custom NAS-only esptool
   logger. Probe chip family, restricted-download/security flags and flash size.
   Preserve all actual values only on NAS, returning fixed readiness booleans.
   Root reviews these before authorizing a full read.
6. For a subsequent authorized backup, reject an unexpected chip or pre-existing/unproved RAM stub,
   unknown size or restricted/security condition requiring review. Read the exact
   detected flash size in bounded chunks, from offset zero, with the reviewed ROM
   or explicitly selected, just-verified packaged RAM reader.
   Send each returned byte chunk directly over the in-process SSH stream to the
   guarded NAS writer. Include a fixed protocol frame type/length; clients never
   select arbitrary destination filenames. Keep the original even if interrupted.
7. Preserve two separate full reads on NAS and compare their lengths/hashes there.
   Flush, fsync and read back each destination before declaring it verified. Save
   chip/size/security evidence, tool versions, source hashes and a completion
   receipt only on NAS. A partial read or unequal image is never a verified backup.
   Keep all reads bounded by the probed size and a reviewed deadline.

The SSH receiver must stream its input directly into the protected writer. Do not
introduce an unprotected Python bootstrap which first buffers the private image.
The WSL sender must not spawn an unprotected child handling plaintext flash data;
the SSH implementation runs inside its already protected Python process.

## Metadata-probe ownership and rollback

`tools/probe_radar_controller.py` defaults to NAS/selection preflight. Its explicit
`--probe` mode contains no flash-image reader, programmer, eraser or RAM-stub call.
It uses a nonblocking, owner-checked WSL user-runtime lock around the entire
operation. Duplicate launchers return a fixed busy status before device access.

Preserve the complete USBIPD machine state on NAS before sharing. Refuse forced
bindings, existing attachments, inconsistent state, or another matching current
or persisted/unplugged registration. `detach --hardware-id` and
`unbind --hardware-id` affect every matching registration, so recheck uniqueness
immediately before each cleanup action. Never use a broad `--all` operation.

The probe records its sharing/attachment intentions and observed registration/
client ownership. On normal completion or failure, detach only its confirmed
attachment and unbind only its newly created registration. Preserve a pre-existing
user binding. Recheck the resulting state, report any unverified cleanup explicitly,
and retain all partial evidence on NAS. An unexpected owner or ambiguous state
requires separate cleanup review; it must not trigger a broader selector.

Probe events wait for flushed/read-back NAS acknowledgements before further
metadata calls. A failure latch prevents normal probe progress after NAS loss.
Only documented normal-reset/serial-close cleanup may continue. Its logger uses a
separate bounded, non-raising buffer in the protected process, so a failed NAS or
diagnostic limit cannot prevent the physical reset; flush cleanup logs afterward
when NAS is available. Report reset requested separately from application startup.

Actual per-device status, inventories, administrator-prompt outcomes and handover
receipts belong on NAS, not in this generic procedure.

## Two-original capture implementation

`tools/backup_radar_controller.py` defaults to a NAS/evidence preflight with no USB
access. Its separate `--backup` maintenance path reuses the probe's exact identity,
singleton, ROM metadata, normal-reset and owned USB cleanup helpers. It requires a
clean saved probe and matching live metadata, refuses secure/restricted/encrypted
states, and accepts the public XIAO C6 flash specification rather than a guessed
size. C6 flash encryption is enabled when its three-bit counter has an odd number
of set bits; numerical counter parity must not be used.

The explicit `--ram-stub` alternative uses only esptool 5.7.0's bundled C6 v2
reader, whose upstream provenance is esp-flasher-stub v2.0.0. Before RAM execution,
preserve its public JSON on NAS and verify its pinned hash, decoded segments,
addresses and entry point. Reject legacy fallback and plugins. Upload that exact
verified object only after the ROM identity/security checks, then prove a C6 stub
on the same port and a fresh matching factory MAC. RAM execution does not program
flash or eFuses. Receipts explicitly record `read_method`, `stub_upload_attempted`,
`stub_uploaded` and `stub_running_verified`. The `--ram-stub` preflight without
`--backup` preserves/verifies provenance without opening USB or uploading code.
Do not silently switch reader modes or retry a failed transport.

`healthdb/controller_backup.py` retains two separate originals under the NAS
controller-backup session. It enforces contiguous bounded chunks, flush/fsync and
byte readback before each acknowledgement, complete lengths and rolling/full-file
hash agreement, then compares both independent originals. Session paths cannot be
reused. Short returned prefixes, interrupted transfers and different versions stay
preserved without a verified-backup claim. Images are never decoded or sent to
application logs or the workstation console.

The reader checks measured end-to-end rate after durable chunks. If the estimate
for both reads exceeds its fixed one-hour read budget, it stops before another
image read, preserves the partial original and its measured estimate on NAS, and
performs only normal-reset/owned USB cleanup. It never silently extends the job.
NAS receipts expose progress and remaining-time estimates for private monitoring.
Cleanup failure returns a nonzero exit even if the two image originals verified.

Synthetic verification:

```powershell
python -m unittest tests.test_controller_backup tests.test_backup_radar_controller tests.test_radar_controller_probe -v
```

## Verified esptool calls

Use the pinned public Python API rather than CLI output files:

```python
# Execute only after the gates above and a root-approved reset mode.
esp = esptool.cmds.detect_chip(
    port=selected_port, baud=115200, connect_mode=approved_mode,
    trace_enabled=False, connect_attempts=1,
)
# Reject unexpected esp.CHIP_NAME, esp.IS_STUB or restricted download mode.
security = esp.get_security_info()
esptool.cmds.attach_flash(esp)
size_label = esptool.cmds.detect_flash_size(esp)
size_bytes = esptool.util.flash_size_bytes(size_label)
# Reject unknown size; never substitute a guessed 4 MB default.
chunk = esptool.cmds.read_flash(
    esp, offset, bounded_count, output=None,
    flash_size=size_label, no_progress=True,
)
# chunk is bytes in protected memory. Send it only to the guarded NAS writer.
```

`output=None` returns bytes without opening an image file. ESP32-C6 inherits the
ROM's slow flash reader, which uses 64-byte transactions, so no `run_stub()` is
required. ROM reads can take considerably longer than stub-assisted reads.

`no_progress=True` suppresses progress only. Install a custom
`esptool.logger.TemplateLogger` through `log.set_logger(...)` before opening the
device, sending all its messages to the protected NAS diagnostic stream. Bound
diagnostic buffers and guard any uncaught stdout/stderr as well.

## Side effects requiring an explicit maintenance decision

Connecting with `default-reset` or `usb-reset` enters download mode and interrupts
the running controller. `no-reset` requires an already available bootloader; it
is not a way to query the normal ESPHome application. Native USB post-connect can
write volatile watchdog registers, and flash attachment can issue transient SPI
power/reset commands. These do not erase/program flash or burn eFuses. Closing
the loader closes serial; restarting the normal application is a separate action.
Do not press BOOT/RESET blindly or run a reset/erase/write/fuse command as recovery.

Flash contains Wi-Fi and other credentials. Its bytes, hashes, identity, complete
logs and recovery evidence belong only on NAS, including failed/partial reads.

## Primary references

- [usbipd WSL procedure](https://github.com/dorssel/usbipd-win/wiki/WSL-support)
- [Microsoft USB connection guidance](https://learn.microsoft.com/en-us/windows/wsl/connect-usb)
- [esptool 5.7.0 release](https://pypi.org/project/esptool/5.7.0/)
- [Pinned esptool command implementation](https://github.com/espressif/esptool/blob/v5.7.0/esptool/cmds.py)
- [ESP32-C6 target](https://github.com/espressif/esptool/blob/v5.7.0/esptool/targets/esp32c6.py)
- [ROM slow reader](https://github.com/espressif/esptool/blob/v5.7.0/esptool/targets/esp32.py)
- [Native USB watchdog handling](https://github.com/espressif/esptool/blob/v5.7.0/esptool/targets/esp32c3.py)
- [Python API and custom logging](https://docs.espressif.com/projects/esptool/en/latest/esp32/esptool/scripting.html)
- [Reset and no-stub options](https://docs.espressif.com/projects/esptool/en/latest/esp32c6/esptool/advanced-options.html)
- [AsyncSSH 2.24.2](https://pypi.org/project/asyncssh/2.24.2/)
- [AsyncSSH interfaces](https://asyncssh.readthedocs.io/en/latest/)
- [Seeed XIAO C6 public memory specification](https://wiki.seeedstudio.com/xiao_esp32c6_getting_started/)
- [C6 flash-encryption counter semantics](https://docs.espressif.com/projects/esp-idf/en/stable/esp32c6/security/flash-encryption.html#relevant-efuses)
- [Bundled v2 stub provenance](https://github.com/espressif/esptool/blob/v5.7.0/esptool/targets/stub_flasher/2/README.md)
- [Upstream esp-flasher-stub v2.0.0](https://github.com/espressif/esp-flasher-stub/releases/tag/v2.0.0)
- [PySerial I/O cancellation](https://pyserial.readthedocs.io/en/latest/pyserial_api.html#serial.Serial.cancel_read)
