# Kitchen clock

ESP32 controller and a local 96 × 16 panel emulator for the kitchen clock discussed in the project notes.

```text
GPS/PPS → Raspberry Pi / Chrony → NTP over Wi-Fi → ESP32 → BLE → iPixel panel
```

The ESP renders large white **HH:MM** on the left of a black 96 × 16 RGB8 PNG, with a small weekday and month/day on the right, for example `FRI` above `NOV 27`. There are no sprites or border, and brightness is fixed at **50%**. Time and date come from `pi-gps.home.arpa`, using UK local time with automatic GMT/BST changes. The ESP controls every pixel and refreshes each minute; no ambient-light sensor is required. The new layout passes decoding, preview and controller tests, and the panel acknowledged the initial image and following minute update. The owner confirmed that the clock is working on 29 November 2026.

## Run the emulator

Requires Node.js 22 or newer. There are no npm dependencies to install. From this directory in PowerShell:

```powershell
npm.cmd start
```

Open <http://127.0.0.1:8765>. Stop with Ctrl+C. Demo mode starts with PC time and clearly identifies its time source. The panel and sensor are simulated in both modes; the emulator does not connect to a real display by Bluetooth.

The emulator retains the earlier native-clock packet and ambient-dimming demo, including seconds: use the light slider or presets to try day/night dimming or simulate a failed sensor. Its layout, traffic and light controls do not represent the current time/date PNG firmware. You can also disconnect/reconnect the simulated panel or rehearse both UK clock changes. Rehearsals start five seconds before the 2026 transitions. The simulated native clock keeps running during a disconnected link; the physical panel's PNG clock holds its last image until BLE reconnects. The emulator's font and colour are illustrative.

To use real NTP from the Pi while retaining the simulated panel:

```powershell
npm.cmd run start:ntp
```

NTP mode leaves the clock unset until a valid reply arrives. It shows the server's stratum, sample age and errors. After an accepted sample it keeps time using a monotonic clock during an outage and reports holdover. It never changes the computer's system clock and has no public NTP fallback. The PC must be able to resolve the Pi's hostname and reach UDP port 123; Chrony must allow NTP clients on your LAN.

To adjust the hostname, port, brightness limits or timing, copy `config.example.json` to `config.local.json` and edit it. Local configuration is ignored by Git. These settings configure the **emulator**; firmware settings are documented separately in [firmware/README.md](firmware/README.md).

## ESP controller

[firmware/kitchen-clock.yaml](firmware/kitchen-clock.yaml) configures ESPHome, with packet handling and controller state in [firmware/ipixel_clock.h](firmware/ipixel_clock.h) and the bitmap/PNG encoder in [firmware/plain_clock_png.h](firmware/plain_clock_png.h). It uses built-in ESPHome components and local helpers.

- The connected controller was identified on 27 November 2026 as an ESP32-S3 (QFN56, revision 0.2), with 16 MB flash and 8 MB PSRAM, on `COM4`. It matches the `esp32-s3-devkitc-1` target; an ESP8266 does not provide the required BLE controller. Serial logging uses UART0 through the CH343 USB bridge.
- Firmware uses fixed 50% brightness; no light sensor or I²C wiring is required.
- Give the panel its specified USB supply. Its current should not run through the ESP's 3.3 V regulator.
- Wi-Fi credentials and the actual panel MAC are saved locally in the ignored firmware `secrets.yaml`. Keep the phone app disconnected while testing ESP control.

See the firmware README for installation, validation, power, discovery and hardware checks. The revised layout compiled, flashed and reset successfully on 27 November 2026; Wi-Fi, Chrony SNTP, fixed 50% brightness and a subsequent minute update were confirmed. Runtime logging is set to INFO.

## Brightness and time behaviour

The hardware firmware requests fixed **50% brightness** after connection and restores it after reconnection. It does not read a light sensor. The emulator keeps its earlier 3–80% ambient-dimming demo, configured separately from the firmware.

UTC stays internal; the ESP converts it to UK local time for the 24-hour clock, weekday and month/day. Seconds are not displayed. A new UTC epoch minute triggers a frame; an SNTP update can force a correction within the current minute. There are no native-face style controls. Each PNG is sent to live slot 0 without saving it to panel flash, in fragments of at most 20 bytes. One frozen image transfers at a time, and the next image uses the latest minute instead of queuing old frames. A final status-3 image acknowledgement confirms transfer completion; it does not prove a visible update.

After its first SNTP update, the ESP keeps advancing time through a Wi-Fi or NTP outage and continues sending images while BLE remains connected. A BLE outage leaves the panel holding its last image; reconnection sends current time and restores brightness. A complete ESP power loss requires a fresh SNTP update before clock images resume.

The development SNTP client validates the response mode, version, leap state, stratum, origin timestamp and receive/transmit timestamps. Its connected UDP socket restricts replies to the configured peer. It is a simple LAN client, without NTS authentication or full NTP clock discipline.

## Checks

```powershell
npm.cmd test
```

The tests exercise real local UDP exchanges with a fake NTP responder, rejected replies and timeouts, the 2036 timestamp rollover, UK clock changes, midnight, holdover, dimming, panel reconnection and the HTTP controls. They do not require the Pi or an ESP.

Firmware validation independently decoded twelve actual runtime C++ RGB8 PNG fixtures with Pillow and verified their previews, dimensions, black/white pixels, clear edges, PNG CRCs and zlib checksums. All seven weekdays and month/year rollovers passed. Controller and packet tests confirm seconds do not redraw, minute and date changes affect the correct regions, midnight changes both, and SNTP can force a refresh within a minute. ACK and watchdog regressions also passed. See [firmware/README.md](firmware/README.md) for commands and results.

## Layout and references

| Path | Purpose |
| --- | --- |
| `src/clock.js` | Time source, local calendar fields, packet builders, dimming, simulated panel |
| `src/ntp.js` | UDP SNTP request and response validation |
| `src/server.js` | Loopback-only emulator server and controls |
| `simulator/` | Pixel canvas and workbench UI |
| `test/` | Node built-in test runner, including UDP fixtures |
| `firmware/` | ESPHome configuration, packet state, plain-clock PNG encoder and firmware checks |

Primary protocol references: [iPixel command documentation](https://github.com/DonKracho/ESPHome-component-iPixel-ble/blob/main/docs/IPIXEL_COMMANDS_DEMYSTIFIED.md), [NTPv4 specification](https://www.rfc-editor.org/rfc/rfc5905), and [ESPHome SNTP](https://esphome.io/components/time/sntp/). These describe implementation choices; they do not confirm the controller in the particular panel you buy.
