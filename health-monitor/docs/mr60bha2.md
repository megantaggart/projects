# MR60BHA2 arrival preparation

From the Windows workstation, `python tools/check_radar_remote.py` runs the
NAS-profile preflight on the agent without opening UART. After the physical
checks below, `python tools/check_radar_remote.py --capture --seconds 30` runs
the bounded capture there. The existing agent-local CLI is still available in
the staged preparation bundle. Both read private serial identifiers from NAS.

Reviewed 2026-12-02 against the official sources below. This is preparation code;
no radar has been identified, connected, flashed or validated by this work.

## Identify the hardware before connecting it

Record the delivered PCB/model markings, connector labels, controller, firmware
label and accessible UART in a NAS device note. Keep photographs and device
identifiers on NAS. Confirm **MR60BHA2**, rather than MR60BHA1 or MR60FDA2.

The current XIAO kit includes an ESP32C6 controller and takes **5 V / 1 A** input.
The raw module specification instead gives a **3.3 V** supply, **3.3 V UART IO**,
up to **600 mA** operating current and a supply capacity greater than **1 A**.
These power connections are different. Do not connect 5 V to raw module IO or
assume a USB-UART adapter's 3.3 V regulator can power the radar.
See the [kit specification](https://www.seeedstudio.com/MR60BHA2-60GHz-mmWave-Sensor-Breathing-and-Heartbeat-Module-p-5945.html),
[raw module specification](https://files.seeedstudio.com/wiki/mmwave-for-xiao/mr60/datasheet/MR60BHA2_Breathing_and_Heartbeat_Module.pdf)
and [carrier schematic](https://files.seeedstudio.com/wiki/mmwave-for-xiao/mr60/sch/mmWave_Sensor_SCH_V1.0.pdf).

| Delivered hardware | Preparation/BOM | Connection gate |
| --- | --- | --- |
| Complete XIAO kit | Supplied carrier/controller; USB-C cable and regulated 5 V supply rated at least 1 A; rigid nonconductive mount | Use the kit's identified input. USB may expose ESPHome or controller logs rather than raw radar bytes. |
| Radar on an identified carrier | Its official carrier schematic; suitable regulated power; 3.3 V logic USB-UART receiver if a raw output is accessible; short signal leads | Verify the carrier's power input, common ground and UART labels before selecting supply voltage. |
| Bare castellated module | Matching reference carrier/breakout, supply/decoupling and boot connections from the official reference design | Carrier design and pin orientation require review; four flying leads are not an approved bare-module power design. |

For passive raw UART capture, after verifying the actual board labels:

| Signal | Receiver connection |
| --- | --- |
| Radar UART0 **TX** | USB-UART **RX**, 3.3 V logic |
| Radar ground | Receiver ground, common with radar supply |
| USB-UART TX, DTR and RTS | Leave disconnected |
| Radar power | Separate verified module/carrier input as above |

RX/GND-only wiring is mandatory. Opening a tty read-only does not guarantee that
its driver stays electrically silent during open, mode changes or restoration;
old echo settings and modem-control transitions can still affect adapter output.
Disconnecting TX/DTR/RTS prevents those host outputs reaching the radar.

The raw module specification identifies UART0 TX0 at pin 17, RX0 at pin 16 and
3.3 V at pin 13; these are raw-module pin numbers, not kit-header positions.
Do not attach a second transmitter to an already driven UART line. The carrier
schematic must decide where passive tapping is possible. If USB is only a
controller console, preserve the existing firmware and stop at identification;
this tool does not install a transparent bridge. No ESP clock or other device is
used as a controller by this preparation.

## Protocol evidence and implementation boundary

The [official TinyFrame manual](https://files.seeedstudio.com/wiki/mmwave-for-xiao/mr60/datasheet/Seeed_Studio_Tiny_Frame_Interface_Breathing_and_Heartbeat.pdf)
and [official receiver implementation](https://github.com/Seeed-Projects/Seeed-mmWave-library/blob/main/src/SeeedmmWave.cpp)
support an initial `01` byte, big-endian 16-bit ID/length/type, one header checksum,
payload and one payload checksum. Each checksum complements the XOR of its
covered bytes. Float payloads are little-endian IEEE-754 binary32. Header size is
8 bytes; payload length excludes both checksums and the header.

| Type | Prepared decoding | Expected payload |
| --- | --- | --- |
| `0x0A13` | Total/breath/heart phase values, without an invented displacement unit | Three floats: 12 bytes |
| `0x0A14` | Breathing-rate estimate | One float: 4 bytes |
| `0x0A15` | Heart-rate estimate | One float: 4 bytes |
| `0x0A16` | Distance-valid flag and distance in cm | uint32 plus float: 8 bytes |
| `0xFFFF` | Reported firmware fields, if received | Four bytes in the official library's field order |

The manual's phase and distance examples show an inconsistent length of four
bytes despite listing larger payloads. The receiver uses the transmitted length
and checks complete, type-specific payload sizes; see the
[official BHA2 decoder](https://github.com/Seeed-Projects/Seeed-mmWave-library/blob/main/src/SEEED_MR60BHA2.cpp)
and [type definitions](https://github.com/Seeed-Projects/Seeed-mmWave-library/blob/main/src/SEEED_MR60BHA2.h).
Unknown types remain raw evidence. Presence/point-cloud types are not decoded or
used to assign a rate to a person. No query, reset or upgrade command is sent.

The [library UART definition](https://github.com/Seeed-Projects/Seeed-mmWave-library/blob/main/src/SeeedmmWave.h)
uses **115200**. The older module specification mentions 1382400 as well as a
115200 GUI setting. This preparation uses **115200, 8 data bits, no parity, one
stop bit** only after confirming the delivered firmware/transport. A silent or
unrecognised stream is a failed arrival gate, not a reason to auto-flash or send
speculative commands. The [official library](https://github.com/Seeed-Projects/Seeed-mmWave-library)
currently describes `main` as shipped v1.0.0, with newer prereleases not validated
on real hardware. No prerelease or new firmware is installed here.

## Mount and first-capture plan

Seeed's current [installation guidance](https://wiki.seeedstudio.com/getting_started_with_mr60bha2_mmwave_kit/)
limits breathing/heart-rate use to sleep. Its example places the radar about 1 m
above the bed head, tilted 45 degrees toward the middle, with the chest within
1.5 m and facing the antenna's normal direction. The same page describes
firmware 1.6.12 while acknowledging ongoing rate-accuracy work; record the actual
version rather than assuming that latest means validated.

Use a rigid, nonconductive bracket with strain relief and an unobstructed antenna
face. Check that cables and mounting cannot fall onto a sleeper. Establish one
target in the monitored area. Avoid nearby radars, moving curtains/plants,
vibrating mounting, reflective metal/mirrors and poor power; do not assume
operation through glazing or furniture. Mark and record the final geometry on
NAS so repeat sessions are comparable. These are a bench/mount plan, not an
assertion of measurement accuracy.

Arrival gates, in order:

1. Match physical model and carrier; record existing controller/radar firmware.
2. Verify supply voltage/current capacity and 3.3 V UART logic before wiring.
3. Identify the raw UART independently of any ESPHome console. Confirm a stable
   `/dev/serial/by-id/` receiver path and that no other process consumes it.
4. Verify NAS availability. Run a short passive capture; inspect full diagnostics
   only on NAS. Confirm checksum-valid documented messages, rates/distance flags,
   nonzero duration and any truncated frames. Keep the original bytes regardless.
5. Check empty-scene, single stationary-target and movement sessions. Mark the
   setup, firmware and target association unverified until reviewed against an
   appropriate independent reference. No thresholds, diagnosis, unattended
   service or dashboard measure is enabled by completing capture alone.

## Prepared code and use

`healthdb/radar_mr60bha2.py` implements incremental bounded framing, strict
checksums, payload-length validation, resynchronisation and passive Linux UART
capture. `tools/check_radar.py` is an agent-side command, not a deployment tool.
Use the project's authorised code-transfer workflow when arrival gates are met;
do not run a serial bridge on a personal computer or forward raw bytes off NAS.

Default preflight **on the NAS agent** creates an unconfirmed profile if absent,
or checks the existing profile. It does not stat, open or configure a UART:

```sh
python3 -B tools/check_radar.py
```

Keep the actual receiver path, firmware label and physical confirmations in NAS
`Health/health-monitor/devices/mr60bha2/profile.json`, never in process arguments,
local notes or terminal output. The template contains no serial identifier and
all confirmation flags start false. After checking the hardware, update these
NAS fields:

| Profile field | Arrival evidence required |
| --- | --- |
| `model`, `model_confirmed` | Physical MR60BHA2 identification |
| `transport`, `transport_confirmed` | Verified `direct-uart-tinyframe` output |
| `supply`, `supply_confirmed` | Identified input and suitable power: `kit_5v_at_least_1a`, `regulated_module_3v3_gt1a`, or `verified_carrier_input` |
| `uart_logic_volts` | Confirm 3.3 V logic |
| `rx_gnd_only_confirmed` | RX and ground connected; TX/DTR/RTS disconnected |
| `serial_by_id` | Selected `/dev/serial/by-id/` receiver path, stored only on NAS |
| `firmware_label` | Recorded firmware, or explicit `unknown` during identification |
| `capture_seconds` | A bounded 1–3600 second preparation session |

Preflight returns fixed gate names and readiness, without printing identifiers.
A ready profile permits a passive preparation capture, without asserting
hardware or measurement validation. Explicit capture generates a generic unique
session name internally:

```sh
python3 -B tools/check_radar.py --capture --seconds 30
```

`--profile` can choose another generic NAS profile path. No raw serial-path,
firmware-label or device-identifier command-line option is supported. No-argument
preflight never starts a capture. Missing/unconfirmed gates prevent UART access.

Each new session is saved exclusively under
`Health/health-monitor/devices/mr60bha2/<session-id>/capture.jsonl`. Session names
must be generic; the tool refuses reuse. Every received chunk, including noise
and corrupt frames, is written as reversible hex and flushed with `fsync` before
decoding. NAS checks occur before writes and failure stops processing without a
local fallback. The terminal receives only counts and status, never wire bytes
or rate values. No database connection is opened.

The log retains host UTC receipt time and monotonic nanoseconds. Clock
synchronisation is explicitly unverified; frames completed across chunks use the
last chunk's arrival time. The sensor supplies no measurement timestamp in these
messages. Frame IDs can repeat and are not deduplication identities. Captures
without an `end` record are incomplete; pending bytes and checksum/discard counts
must be reviewed. Errors during setup, reads or restoration produce a failed end
record with diagnostics on NAS when storage remains available. An earlier capture
failure remains the primary error if cleanup also fails. Closing the descriptor
and log is always attempted; terminal failures return only a safe error type. NAS failure
can prevent an end record and never causes a local diagnostic fallback.
Slow NAS writes can overflow a hardware receive buffer; this
preparation makes no lossless-throughput claim before hardware testing.

Decoded rates are tagged `contactless_radar_estimate` / `estimated`, unreviewed,
with unknown sensor time, target association and signal quality. Zero, negative
and nonfinite rate reports are flagged; they are not normal readings or evidence
of absent physiology. The distance flag must be exactly one before a distance
is available. Raw float bytes remain recoverable. No clinical/direct-measurement
mapping, fabricated quality score, person assignment or automatic import exists.

Synthetic verification:

```powershell
python -m unittest discover -s tests -p test_radar_mr60bha2.py -v
```

Hardware validation, live serial capture, deployment, ESP flashing, clinical
validation and product-specific firmware compatibility remain arrival gates.
