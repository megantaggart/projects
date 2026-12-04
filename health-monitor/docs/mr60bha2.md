# MR60BHA2 arrival preparation

For a complete XIAO ESP32C6 kit, start with the factory Wi-Fi path below. Its
external carrier USB-C input is power-only. The separate USB-C socket on the
XIAO is its upload/console port, not a raw-radar capture transport.

From the Windows workstation, `python tools/check_radar_remote.py` runs the
NAS-profile preflight on the agent without opening UART. After the physical
checks below, `python tools/check_radar_remote.py --capture --seconds 30` runs
the bounded capture there. The existing agent-local CLI is still available in
the staged preparation bundle. Both read private serial identifiers from NAS.

Reviewed 2026-12-04 against the official sources below. This document describes
the procedure; actual device inventory and acceptance evidence belong on NAS.
Software verification does not establish measurement accuracy or hardware validation.

## Complete kit: preserve the factory controller

The complete kit already contains a Wi-Fi-capable XIAO ESP32C6. It does not need
a dedicated Raspberry Pi or a second ESP32. Use the carrier's USB-C power input
with a regulated 5 V supply rated at least 1 A. The four-wire Grove expansion port is
GPIO expansion, not a second USB connector; leave it unused during arrival.

### The kit has separate power and upload USB-C sockets

The official [hardware photograph](https://files.seeedstudio.com/wiki/mmwave-for-xiao/mr60/hardware-overview.jpg)
labels the carrier's edge socket **Power Input** and the socket on the small
XIAO board on the reverse side **Upload Port**. The
[carrier schematic](https://files.seeedstudio.com/wiki/mmwave-for-xiao/mr60/sch/mmWave_Sensor_SCH_V1.0.pdf)
confirms J2 is power-only: its four USB data pins, DP1/DN1 (A6/A7) and DP2/DN2
(B6/B7), have explicit no-connect markers. USB device enumeration through J2
is therefore not expected, even with a working data cable.

For an authorised controller identification/backup step, disconnect power before
opening the case, leave the XIAO seated, and connect the computer's data cable
to the USB-C socket on the XIAO itself. Leave the external power-input socket
unplugged. First inspect USB enumeration without opening serial or pressing
BOOT/RESET. Changing the connector does not flash the device or turn the ESPHome
console into a raw radar UART.

Seeed documents this provisioning path for its factory ESPHome firmware:

1. Power the kit and allow about a minute for its fallback Wi-Fi hotspot.
2. On a phone, join `seeedstudio-mr60bha2`; if necessary, choose to stay connected
   despite the network having no Internet access.
3. Open `http://192.168.4.1/` and enter the intended 2.4 GHz Wi-Fi credentials
   privately on that device. Use the Wi-Fi settings, not the firmware-upload
   function. Return the phone to its normal network afterward.
4. Identify the resulting ESPHome advertisement/DHCP lease using a protected
   NAS-only inventory. Do not add the sensor to Home Assistant: the collection
   path must not place health states in the HAOS recorder or its local backups.

The [Seeed connection guide](https://wiki.seeedstudio.com/ha_with_mr60bha2/)
describes the hotspot, and the
[published factory-project YAML](https://github.com/Seeed-Studio/xiao-esphome-projects/blob/main/projects/seeedstudio-mr60bha2-kit/seeedstudio-mr60bha2-kit.yaml)
contains `wifi.ap` and `captive_portal`. It does not contain an Improv BLE or
Improv serial provisioning block. The
[ESPHome captive-portal documentation](https://esphome.io/components/captive_portal/)
describes the one-minute fallback and manual setup address. A missing hotspot
is an identification problem to investigate, not permission to reflash.

### Check the API before subscribing to health states

The reviewed public Seeed YAML has a bare `api:` block, no API encryption key,
and an unauthenticated ESPHome OTA block. Do not infer an encrypted channel from
the device's presence on a password-protected Wi-Fi network. The delivered
firmware may differ, so record its actual metadata before deciding to change it.
The same YAML configures `USB_SERIAL_JTAG` DEBUG logging; USB-C must therefore
not be passed to the TinyFrame UART receiver on that evidence alone.

Use a NAS-hosted client of the
[ESPHome native API](https://github.com/esphome/aioesphomeapi) for direct
collection, with an explicit per-device Noise PSK and no plaintext retry after
an encrypted connection fails. The
[API configuration](https://esphome.io/components/api/) supports a 32-byte
base64 encryption key. Before subscription, verify device identity, actual
firmware/project version, connection security and the entity descriptions.
Metadata-only identification must not subscribe to states, request sensor logs,
change lights/settings, reboot, or send radar commands.

If the delivered firmware cannot provide the protected API, keep it unchanged
until a controlled controller update is ready. Preserve the actual controller
flash/configuration on NAS first, record its hash and recovery procedure, and
keep controller firmware separate from radar-module firmware. Do not use the
vendor web installer's Connect button as a discovery tool: the guide describes
that action as a firmware installation. Do not update the radar merely to add
Wi-Fi or API encryption to its separate XIAO controller.

Any resulting firmware build directory, resolved YAML, secrets, flash backup,
device inventory and full diagnostics belong on verified NAS storage. Builds
containing credentials must not use a node's default local ESPHome directory.
Only generic configuration templates without credentials or device identifiers
belong in this repository.

### Direct collector boundary

The native-API collector is a separate transport from the raw TinyFrame tool
below; that tool has not become an ESPHome collector. A future collector must:

- Start only after checking the NAS mount and the Linux no-swap/core-dump guards;
  read the target address and key from a protected NAS profile.
- Preserve received API messages and entity metadata on NAS before deriving
  observations, with host receipt time separate from unknown measurement time.
  Do not claim API messages are the radar's original UART frames.
- Disconnect on NAS failure, keep no local spool, and reconnect automatically
  with bounded backoff. Mark the outage as a gap: no factory historical backlog
  or device acknowledgement guarantee has been established.
- Keep initial/reconnected entity states distinguishable from new measurements.
  A subscription snapshot or unchanged value is not proof of a new sample.
- Retain missing/invalid values and availability explicitly. Never turn a zero,
  stale value or unavailable target into a normal physiological observation.
- Keep estimates unreviewed, without inferred subject identity or clinical
  alerts, until mounting, stationary single-target behaviour, timing, stale
  data, NAS interruption and host restart have been checked.

The current Seeed guide describes held last values outside the measurement
range and possible interference. Host arrival time alone therefore cannot prove
that a rate is fresh. Preserve that limitation instead of inventing a sensor
timestamp or interpreting every reconnect snapshot as a new rate reading.

### Prepared metadata-only checker

`healthdb/radar_esphome.py` and `tools/check_radar_esphome.py` prepare that first
identification step, not a health subscription or automatic service. Run the
agent-side CLI from a staged NAS code snapshot in an ordinary-user Linux cgroup
with `memory.swap.max=0` and `memory.swap.current=0`. Dumpability is disabled and
checked before private profile reads. The default invocation creates/checks
NAS `devices/mr60bha2/esphome-profile.json` without importing an API client or
opening a network/serial connection:

```sh
python3 -B tools/check_radar_esphome.py
```

The separate `--identify` action requires the optional `aioesphomeapi` dependency
and a physically confirmed NAS profile: exact model/controller, explicit
metadata permission, a literal private LAN address on port 6053, expected device
name/MAC from the NAS inventory, a bounded timeout, and a valid per-device PSK.
The NAS profile remains separate from the direct-UART profile. Keep all real
profile fields out of command arguments and local build/runtime directories.

For a known factory firmware that has no encrypted API, metadata identification
alone can instead use the explicit NAS profile mode
`plaintext-identification-only`, an empty PSK, and
`plaintext_metadata_allowed=true`. It records the peer as unauthenticated. It
does not permit state/log subscription or create a health record. An encrypted
connection failure never retries in plaintext or modifies a stored key.

The checker permits only connect, device information, entity/service
descriptions and disconnect. It disables the API client's implicit time
provision and dial-back behaviour. It sends no entity commands, subscribes to no
states/logs, and reads no USB console. Detailed diagnostics and immutable
metadata reports are flushed only to NAS; terminal output contains fixed
statuses/booleans. A NAS start receipt must be flushed before device contact.
Profile gates and code tests are not evidence of delivered firmware validation.

## Current native-component build candidate

The [2026.11.2 candidate](../devices/mr60bha2/esphome-2026.11.2-no-ota.yaml)
and [current public source pins](../devices/mr60bha2/public-current-source-pins.json)
describe the current controller build path. The 2024.12.2 files below remain a
factory-era compatibility and recovery reference. Neither a template nor source
review establishes a successful build, installation or hardware acceptance.

Use a separate protected build environment with Python 3.12 or newer within
the release's supported range, below 3.16, and the native `toolchain: esp-idf`
with ESP-IDF 5.5.6. These are the pinned release's
[Python requirement](https://github.com/esphome/esphome/blob/2026.11.2/pyproject.toml)
and [toolchain/framework settings](https://github.com/esphome/esphome/blob/2026.11.2/esphome/components/esp32/__init__.py).
Do not reuse the controller-recovery environment or carry its esptool version
into the build. Record resolved dependency versions and every downloaded archive
hash on NAS before compiling private configuration; the public pins alone are
not a complete dependency lock.

Public Python packages and compiler/framework tools may live in a fresh,
ordinary-user local directory. Keep it read-only during private compilation.
Retain source/download archives and resolved version/hash manifests on NAS.
Private YAML, secrets, generated source/CMake state, temporary files, compiler
caches, logs and firmware artifacts must stay on verified NAS. Apply inherited
write confinement and a zero-swap cgroup to the compiler tree, and verify that
the hard core limit and host handler protect descendants after exec. Resolve
public dependencies first, then deny Internet socket creation for private builds.

The candidate uses ESPHome's
[native `seeed_mr60bha2` component](https://github.com/esphome/esphome/tree/2026.11.2/esphome/components/seeed_mr60bha2)
for breathing rate, heart rate, distance, target count and target presence. It
keeps the identified kit wiring and 115200 8N1 UART rather than loading a floating
external component or updating the separate radar module. Presence and target
count are additional source outputs, not proof that a rate belongs to a person
or is fresh or accurate.

Keep station `ssid`, `password` and `networks` absent. Both the factory-era
[saved Wi-Fi structure](https://github.com/esphome/esphome/blob/4b51ba3fa4061df52e6c8abeac3d074003073502/esphome/components/wifi/wifi_component.h)
and the [current structure](https://github.com/esphome/esphome/blob/2026.11.2/esphome/components/wifi/wifi_component.h)
are packed 33/65-byte SSID/password arrays, exactly 98 bytes. The
[current Wi-Fi lookup](https://github.com/esphome/esphome/blob/2026.11.2/esphome/components/wifi/wifi_component.cpp)
still uses key `88491487` when no station is configured, and the
[ESP32 backend](https://github.com/esphome/esphome/blob/2026.11.2/esphome/components/esp32/preferences.cpp)
still uses namespace `esphome` and an exact-length blob check. Configured station
networks instead use a configuration/version-derived key in this release, unlike
the older compilation-time-derived key. The stable unconfigured-station path is
a compatibility fact, not evidence that the delivered NVS contains usable
credentials. A failed NVS open can still cause automatic NVS erasure on boot.

Use private `preserve-partitions.csv` derived from the verified original NAS
image, retaining its exact labels, offsets, sizes and flags. ESPHome's generated
default NVS size for this configuration changed from `0x6D000` in 2024.12.2 to
`0x70000` in 2026.11.2; omitting OTA
does not remove the generated OTA slots. Compare the built binary partition table
with the preserved original, alongside the application descriptor, image bounds
and NVS compatibility checks. Review the exact application-only artifact,
selected application partition and recovery procedure before any write. Leave
the original bootloader, partition table, boot selection and NVS intact; do not
substitute a merged factory image or erase operation.

Require separate per-device API Noise and fallback-AP keys. The candidate omits
OTA, web server, captive portal, MQTT and Home Assistant actions, with serial
logging disabled; its protected fallback AP offers no HTTP setup/upload page.
Keys, resolved YAML, generated code, build directories, dependency caches,
compiler logs, firmware artifacts and detailed acceptance evidence stay only on
verified NAS storage. Guard private processing against swap and core dumps, and
fail on NAS loss without a local fallback. Compilation is preparation; encrypted
identity, entity mapping, reconnect/gap behaviour and hardware acceptance remain
separate gates before health collection.

## Factory-era compatibility and recovery reference

The generic
[2024.12.2 reference](../devices/mr60bha2/esphome-2024.12.2-no-ota.yaml)
targets the vendor's public project-2.0 configuration and retains its historical
external-component interface for compatibility and recovery review. Its
[public source manifest](../devices/mr60bha2/public-source-pins.json)
pins the compiler release/commit, ESP-IDF release, platform commit, Noise library
version and a historical vendor component commit. Project version 2.0 alone
cannot prove the original floating `main` component revision, so this is a
compatibility candidate, not a claim to reproduce an original binary exactly.

The candidate keeps the vendor name/MAC suffix, ESP32-C6 board definition,
4 MB flash setting, GPIO16/17 radar UART at 115200, GPIO22/23 I2C, GPIO1 LED,
BH1750 and the project-2.0 breathing/heart-rate/distance entities. It retains the
external component rather than changing to newer presence/target-count APIs or
updating radar firmware. The modified project version distinguishes the security
variant without renaming the network device or entities.

The security changes are deliberately small:

- Require a unique, nonzero 32-byte Noise PSK for the native API.
- Compile with logger level `NONE` and serial baud rate zero; no sensor debug
  output or UART log capture is used as a data path.
- Omit OTA, captive portal, web server, MQTT and Home Assistant actions. USB is
  the initial maintenance route. In this release the captive portal adds a web
  firmware-upload handler separately from native OTA, so leaving it enabled
  would defeat a plan that only password-protected native OTA.
- Keep the fallback AP's factory SSID but require a separate strong per-device
  AP PSK. It offers encrypted API access, not an HTTP provisioning/upload page.
  It is not an open setup network.

Supply the two `!secret` values only in a private NAS build directory. This
repository contains no usable keys or sample secret values. The resolved YAML,
firmware, compiler output, caches, dependency archives/hashes and recovery notes
must remain on NAS. The public manifest is not a complete dependency lock:
transitive versions and archive hashes still require capture before any build.

### Preserve the provisioned Wi-Fi settings

Do not add station `ssid`, `password` or `networks` entries. In the pinned
[Wi-Fi implementation](https://github.com/esphome/esphome/blob/4b51ba3fa4061df52e6c8abeac3d074003073502/esphome/components/wifi/wifi_component.cpp),
an initially unconfigured station uses preference key `88491487`, then loads
the saved station before deciding between station/AP operation. Its
[saved structure](https://github.com/esphome/esphome/blob/4b51ba3fa4061df52e6c8abeac3d074003073502/esphome/components/wifi/wifi_component.h)
is packed SSID/password arrays of 33/65 bytes; the
[ESP32 backend](https://github.com/esphome/esphome/blob/4b51ba3fa4061df52e6c8abeac3d074003073502/esphome/components/esp32/preferences.cpp)
uses the `esphome` NVS namespace. The pinned Wi-Fi schema accepts an AP without
configured station networks, so keeping that AP allows this saved-key path
without retaining the captive portal. These are source compatibility facts,
not proof that every firmware update preserves credentials.

Before any later installation, verify the preserved original partition table,
application descriptor/framework version and NVS against the candidate. An
application-only write must stay inside the reviewed application partition and
leave NVS, boot selection, partition table and bootloader intact. Do not erase
flash or upload a merged factory image as a shortcut. A failed NVS open can
cause the ESP32 backend to erase NVS, so keeping the version and schema does not
replace these checks or the original verified backup.

Current [Wi-Fi documentation](https://esphome.io/components/wifi/)
describes retention for provisioned credentials with no configured station
credentials and non-erasing OTA; that statement is not a guarantee for arbitrary
serial uploads or cross-version migrations. The separate
[current OTA documentation](https://esphome.io/components/ota/esphome/)
describes encrypted OTA in newer releases. This compatibility candidate does not
upgrade merely to gain it and does not enable plaintext firmware transport.

ESPHome 2024.12.2 and its dependencies are older releases. API encryption and
removing unused update/web paths reduce exposure; they do not establish current
security support or prove that the firmware is fully patched. A later version
upgrade requires its own compatibility and security review.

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
