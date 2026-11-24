# ESP32 kitchen clock firmware

ESPHome controls the panel over BLE; the panel draws and advances its own built-in clock. Time comes only from `pi-gps.home.arpa`, via SNTP to your local Chrony server. `Europe/London` converts UTC to UK local calendar fields, including BST/GMT. No Home Assistant installation or internet time service is needed at runtime.

This is a starter for an **iPixel Color-compatible** panel. Similar branding, panel dimensions, or an emulator do not confirm compatibility. The provisional board is `esp32-s3-devkitc-1`; change the board and pins for the ESP you actually connect before flashing it.

## Wiring

| BH1750 breakout | Provisional ESP32-S3 |
| --- | --- |
| VCC/VIN | 3V3 |
| GND | GND |
| SDA | GPIO8 |
| SCL | GPIO9 |
| ADDR | Low/default for address `0x23` |

Use the panel's own specified USB power supply. The ESP communicates with it wirelessly. Check the sensor breakout's labels and the actual ESP pinout; GPIO8/9 here are configurable examples. Position the BH1750 so the panel does not shine directly onto it.

## Prepare and validate

From this directory, with a supported Python installed:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item secrets.example.yaml secrets.yaml
```

Edit `secrets.yaml` with your Wi-Fi credentials, a long OTA password, and the panel's BLE MAC address. A placeholder file may already be present from development validation; replace every placeholder. `secrets.yaml`, the virtual environment, and build outputs are ignored by Git. On this workstation the Python launcher is `python3.14.exe` if `python` is unavailable.

```powershell
.\.venv\Scripts\python.exe -m esphome config kitchen-clock.yaml
.\.venv\Scripts\python.exe -m esphome compile kitchen-clock.yaml --only-generate
.\.venv\Scripts\python.exe -m esphome compile kitchen-clock.yaml
```

The first command checks YAML/schema and references; `--only-generate` checks ESPHome code generation. The full compile also builds the ESP-IDF C++ firmware and downloads a toolchain on first use. None of these commands flashes hardware.

Validated on 24 November 2026 with placeholder secrets: configuration validation, C++ generation, and the full ESP32-S3 firmware/bootloader build all passed using ESPHome `2026.11.0`, ESP-IDF `5.5.6` and GCC `14.2.0`. The generated copy of `ipixel_clock.h` matched the source file. Build usage was 134,147/341,760 bytes RAM (39.3%) and 1,099,811/1,835,008 bytes application flash (59.9%). Factory/OTA binaries and ELF output are in `.esphome/build/kitchen-clock/build/` and are ignored. No hardware was flashed; panel compatibility, NTP reachability and sensor operation remain hardware acceptance checks.

After the actual board and pins are checked, an initial USB upload can use:

```powershell
.\.venv\Scripts\python.exe -m esphome run kitchen-clock.yaml --device COM_PORT
```

Replace `COM_PORT` with the connected board's serial port. The firmware logs advertisements named `LED_BLE_...` to help identify the panel MAC. A phone BLE scanner is another option. Close iPixel Color while testing so it does not hold the panel connection.

## Controller behavior

- Wait for an actual SNTP callback before writing panel time. With no initial NTP reply, the firmware leaves the panel time alone and can still apply ambient brightness.
- Apply local time and clock mode after connection, on SNTP updates, on local date/DST changes, and every five minutes. BLE automatically reconnects after panel power interruptions.
- Serialize packet writes; wait up to two seconds for each matching command notification. An absent ACK leaves the command pending and starts a ten-second retry delay. A completed BLE write alone is never counted as panel acknowledgement.
- Keep the ESP clock running through Wi-Fi/NTP outages. `Seconds since NTP update` reports holdover age. No external RTC is assumed; a complete ESP power loss needs a fresh NTP reply.
- Map 0-500 lux logarithmically to 3-80% panel brightness; smooth the mapped target with a five-second exponential time constant. The first valid reading initializes immediately. Require two integer percentage points of change and at least three seconds between brightness attempts.
- Hold the last brightness for invalid/negative readings or a sensor that stops reporting. `Ambient sensor valid` becomes false when the latest valid sample is older than 15 seconds. With no valid reading yet, the requested brightness is 3%.

Edit the constants in `ipixel_clock.h` to tune dimming alongside the emulator. `clock_style`, 24-hour format, optional date, service UUID and characteristic UUIDs are substitutions in `kitchen-clock.yaml`. Clock style support varies with panel firmware; start with style 0.

There is no Home Assistant API configured. Diagnostic sensors exist in ESPHome and can be exposed later if wanted. `Clock commands acknowledged` means the panel acknowledged time and clock-mode commands on the current connection; it does not verify display tick phase. Bluetooth transfer delay and whole-second clock fields prevent GPS/PPS precision at the display.

## Hardware acceptance checks

1. Confirm the manual names iPixel Color, then identify the BLE address and advertised GATT service/characteristics. Expected service: `000000fa-0000-1000-8000-00805f9b34fb`; write: `0000fa02-0000-1000-8000-00805f9b34fb`; notify: `0000fa03-0000-1000-8000-00805f9b34fb`.
2. Check `pi-gps.home.arpa` resolves on the ESP's Wi-Fi network and Chrony permits NTP clients on that subnet (UDP 123). Local DNS and NTP must work without an internet connection.
3. Watch the serial log for the SNTP update and acknowledged clock-mode message. Confirm the actual time, 24-hour style, date and readable minimum brightness visually.
4. Power-cycle the panel, then the ESP, and confirm clock and brightness recover. Temporarily stop NTP and cover/disconnect the light sensor; check holdover and the retained brightness.
5. Exercise GMT/BST boundary behavior in the emulator before checking it on real hardware. Do not change the production Chrony server's time for this test.

## Protocol and implementation references

The packet definitions are independently implemented from these upstream protocol descriptions:

- [DonKracho iPixel command documentation](https://github.com/DonKracho/ESPHome-component-iPixel-ble/blob/main/docs/IPIXEL_COMMANDS_DEMYSTIFIED.md): time, digital clock and brightness fields; acknowledgement formats.
- [Upstream BLE UUID definitions](https://github.com/DonKracho/ESPHome-component-iPixel-ble/blob/main/components/ipixel_ble/ipixel_ble.h): service and characteristic UUIDs.
- [ESPHome BLE client](https://esphome.io/components/ble_client/) and [BLE sensor](https://esphome.io/components/sensor/ble_client/): transport actions and notification parsing.
- [ESPHome time](https://esphome.io/components/time/), [SNTP](https://esphome.io/components/time/sntp/) and [BH1750](https://esphome.io/components/sensor/bh1750/): timezone, local NTP source and light sensor configuration.

The project uses built-in ESPHome components plus the local helper header; it does not fetch an external iPixel component or inherit its hardcoded timezone handling. Packet compatibility, ACK timing, clock appearance and actual panel dimming still require the real panel.
