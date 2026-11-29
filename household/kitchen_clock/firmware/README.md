# ESP32 kitchen clock firmware

ESPHome renders large white **HH:MM** on the left 60 pixels of a black 96 × 16 RGB8 PNG. A small weekday appears above month/day on the right, for example `FRI` above `NOV 27`, using 3 × 5 glyphs. Seconds, sprites and borders are omitted; brightness is fixed at **50%**. The PNG uses LZ77 and fixed-Huffman DEFLATE compression, with no palette. The ESP sends a new image for each minute over BLE. Time comes only from `pi-gps.home.arpa`, via SNTP to your local Chrony server. `Europe/London` supplies the local time and date, including BST/GMT. No ambient-light sensor, Home Assistant installation or internet time service is needed at runtime.

On 27 November 2026, the controller on `COM4` was identified as an ESP32-S3 (QFN56, revision 0.2), with 16 MB flash and 8 MB PSRAM, matching the `esp32-s3-devkitc-1` target. The revised layout compiled, flashed and reset successfully. Wi-Fi, Chrony SNTP and 50% brightness were verified; the panel reported model `0x84` (96 × 16). It acknowledged the initial time/date image in 661 ms and the following minute's changed image in 691 ms, without a reset between them. The owner confirmed that the clock is working on 29 November 2026. Runtime logging is set to INFO. The actual panel MAC is saved locally in the ignored `secrets.yaml`.

Observed native faces on this panel:

| Style | Visual result |
| --- | --- |
| `0` | Factory `LED`; no clock despite acknowledgement |
| `1` | Clock with Mario character |
| `7` | Clock with coloured border |

The custom PNG supplies the clock digits, separators and small date text, so no native-face style setting is used.

Earlier compact PNGs were acknowledged while the visible time stayed fixed. The current encoder follows the [RGB8 format used by another ESP32 implementation](https://github.com/FRSname/iPIXEL-Control-PC-App/blob/main/esp32-firmware/src/png_encode.cpp); that format was visually verified with the seconds layout. The precise reason the earlier compact format froze is not established.

Serial logging uses `hardware_uart: UART0` through the board's CH343 USB bridge, currently exposed as `COM4`.

## Power

Use the panel's own specified USB power supply and power the ESP separately. The ESP communicates with the panel wirelessly. No light sensor or I²C wiring is required.

## Prepare and validate

From this directory, with a supported Python installed:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path secrets.yaml)) { Copy-Item secrets.example.yaml secrets.yaml }
```

Wi-Fi credentials and the actual panel MAC are already saved locally in `secrets.yaml`; keep that file when reusing this checkout. For a new setup, edit it with your Wi-Fi credentials, a long OTA password, and the panel's BLE MAC address, replacing every placeholder. `secrets.yaml`, the virtual environment, and build outputs are ignored by Git. On this workstation the Python launcher is `python3.14.exe` if `python` is unavailable.

```powershell
.\.venv\Scripts\python.exe -m esphome config kitchen-clock.yaml
.\.venv\Scripts\python.exe -m esphome compile kitchen-clock.yaml --only-generate
.\.venv\Scripts\python.exe -m esphome compile kitchen-clock.yaml
```

The first command checks YAML/schema and references; `--only-generate` checks ESPHome code generation. The full compile also builds the ESP-IDF C++ firmware and downloads a toolchain on first use. None of these commands flashes hardware.

The revised time/date ESP32-S3 build, USB flash and reset passed using ESPHome `2026.11.0`, ESP-IDF `5.5.6` and GCC `14.2.0`. Factory/OTA binaries and ELF output are in `.esphome/build/kitchen-clock/build/` and are ignored. The panel acknowledged the initial frame and following minute update.

The PNG test compiles and runs the actual C++ encoder with the installed WSL `g++`, then independently decodes its output with Pillow. Twelve fixtures passed, producing 263–297-byte RGB8 PNGs, with readable render previews, black/white pixels, a clear gutter and edges, valid PNG CRCs and zlib checksums. They cover all seven weekdays, December 31 → January 1 and October 31 → November 1. From this directory, with Pillow and WSL `Ubuntu-24.04` providing `/usr/bin/g++`:

```powershell
.\.venv\Scripts\python.exe test\verify_plain_clock_png.py
```

[test/ipixel_clock_state.cpp](test/ipixel_clock_state.cpp) passed tests against the actual helper for frozen fragments, ACK routing/finality, CRC failures, initial NTP gating, reconnects, minute coalescing, same-minute SNTP refresh and watchdog expiry, including millisecond wraparound. [test/verify_clock_transport_packet.py](test/verify_clock_transport_packet.py) independently validated variable packet lengths, payload CRC, live slot and PNG contents. Seconds leave the packet unchanged; a minute changes only the time, a date changes only the calendar, and local midnight changes both.

The ignored `wifi-setup.local.yaml` overlay supplied temporary serial diagnostics for initial Wi-Fi checks; its runtime logging is now set to INFO. Keep local diagnostic files out of Git.

An initial USB upload can use:

```powershell
.\.venv\Scripts\python.exe -m esphome run kitchen-clock.yaml --device COM_PORT
```

Replace `COM_PORT` with the connected board's serial port. The firmware logs advertisements named `LED_BLE_...` to help identify the panel MAC. A phone BLE scanner is another option. Close iPixel Color while testing so it does not hold the panel connection.

## Controller behavior

- Wait for an actual SNTP callback before sending clock images. With no initial NTP reply, the firmware leaves the existing panel content alone and can still apply fixed brightness.
- Render large 24-hour `HH:MM` with a small weekday and month/day as a variable-length RGB8 PNG, wrapped in a 15-byte iPixel image header for live slot 0. Nothing is saved to panel flash. Send one image per UTC epoch minute; an SNTP update can force a correction in the current minute. A 200 ms scheduler coalesces updates to the latest minute after each transfer.
- Send one time, brightness or image command per script invocation. Send each frozen image in fragments of at most 20 bytes, paced by GATT write completion. After the last fragment, wait up to eight seconds for final image status `3`; status `1` is not a completed image, and status `0` is an error. A ten-second watchdog covers the whole operation. A failed or stalled transfer reconnects BLE to reset it.
- After the first SNTP update, keep the ESP clock and outgoing images advancing through Wi-Fi/NTP outages while BLE remains connected. `Seconds since NTP update` reports holdover age. A complete ESP power loss needs a fresh NTP reply.
- A BLE outage leaves the physical panel holding its last image. Reconnection restores fixed brightness and sends a current clock image. The older emulator instead simulates a native panel clock that keeps running while disconnected.
- Request fixed 50% brightness after connection and restore it on reconnection. Brightness does not depend on room light; no sensor is configured.

Edit `BRIGHTNESS_PERCENT` in `ipixel_clock.h` to change the fixed level. `plain_clock_png.h` owns the layout, glyphs and PNG encoder; its inputs are hour, minute, ESPHome weekday (Sunday = 1), month and day. All fields come from UK local time. There are no native-face controls. The emulator retains its separate seconds, native-clock packet and ambient-dimming demo. The NTP server, service UUID and characteristic UUIDs remain substitutions in `kitchen-clock.yaml`.

There is no Home Assistant API configured. Diagnostic sensors exist in ESPHome and can be exposed later if wanted. `Clock image acknowledged` means a complete PNG received final status `3` on the current connection; it does not prove correct appearance or display tick phase. Bluetooth transfer delay prevents GPS/PPS precision at the display.

## Hardware acceptance checks

1. Confirm the manual names iPixel Color, then identify the BLE address and advertised GATT service/characteristics. Expected service: `000000fa-0000-1000-8000-00805f9b34fb`; write: `0000fa02-0000-1000-8000-00805f9b34fb`; notify: `0000fa03-0000-1000-8000-00805f9b34fb`.
2. Check `pi-gps.home.arpa` resolves on the ESP's Wi-Fi network and Chrony permits NTP clients on that subnet (UDP 123). Local DNS and NTP must work without an internet connection.
3. Watch for the SNTP update, `Plain clock frame ... acknowledged` and brightness acknowledgement. Confirm large white `HH:MM`, a small correct weekday/month/day, no seconds, sprites or border, and readable fixed brightness visually. Check the next minute transition and local midnight date rollover.
4. Power-cycle the panel, then the ESP, and confirm clock images and fixed brightness recover. Temporarily stop NTP and check holdover. Disconnect BLE and verify that the last image holds until reconnection.
5. Exercise GMT/BST boundary behavior in the emulator before checking it on real hardware. Do not change the production Chrony server's time for this test.

## Protocol and implementation references

The packet definitions are independently implemented from these upstream protocol descriptions:

- [DonKracho iPixel command documentation](https://github.com/DonKracho/ESPHome-component-iPixel-ble/blob/main/docs/IPIXEL_COMMANDS_DEMYSTIFIED.md): image, time and brightness fields; acknowledgement formats.
- [pypixelcolor image framing](https://github.com/lucagoc/pypixelcolor/blob/main/src/pypixelcolor/commands/send_image.py#L273-L307) and [transfer sequencing](https://github.com/lucagoc/pypixelcolor/blob/main/src/pypixelcolor/lib/transport/send_plan.py#L93-L110): PNG payload length, CRC, live slot and window acknowledgements.
- [Upstream BLE UUID definitions](https://github.com/DonKracho/ESPHome-component-iPixel-ble/blob/main/components/ipixel_ble/ipixel_ble.h): service and characteristic UUIDs.
- [ESPHome BLE client](https://esphome.io/components/ble_client/) and [BLE sensor](https://esphome.io/components/sensor/ble_client/): transport actions and notification parsing.
- [ESPHome time](https://esphome.io/components/time/) and [SNTP](https://esphome.io/components/time/sntp/): timezone and local NTP source configuration.

The project uses built-in ESPHome components and local helper headers. The time/date layout passes runtime rendering, packet and controller tests, and the panel acknowledged the initial image and following minute update.
