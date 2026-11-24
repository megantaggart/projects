# Kitchen clock

ESP32 controller and a local 96 × 16 panel emulator for the kitchen clock discussed in the project notes.

```text
GPS/PPS → Raspberry Pi / Chrony → NTP over Wi-Fi → ESP32 → BLE → iPixel panel
                                                 ↑
                                          BH1750 room light
```

The intended source is `pi-gps.home.arpa`, using UK local time with automatic GMT/BST changes. The controller restores the panel clock after reconnection, corrects it every five minutes, and adjusts brightness to ambient light. The actual panel's iPixel compatibility, minimum brightness and clock styles still need checking when it arrives.

## Run the emulator

Requires Node.js 22 or newer. There are no npm dependencies to install. From this directory in PowerShell:

```powershell
npm.cmd start
```

Open <http://127.0.0.1:8765>. Stop with Ctrl+C. Demo mode starts with PC time and clearly identifies its time source. The panel and sensor are simulated in both modes; the emulator does not connect to a real display by Bluetooth.

Use the light slider or presets to try day/night dimming, simulate a failed sensor, disconnect/reconnect the panel, or rehearse both UK clock changes. Rehearsals start five seconds before the 2026 transitions. The simulated panel has its own running clock: it keeps going during a disconnected link and receives corrections after reconnection. Its font and colour are illustrative, rather than a reproduction of an untested panel's firmware.

To use real NTP from the Pi while retaining the simulated panel:

```powershell
npm.cmd run start:ntp
```

NTP mode leaves the clock unset until a valid reply arrives. It shows the server's stratum, sample age and errors. After an accepted sample it keeps time using a monotonic clock during an outage and reports holdover. It never changes the computer's system clock and has no public NTP fallback. The PC must be able to resolve the Pi's hostname and reach UDP port 123; Chrony must allow NTP clients on your LAN.

To adjust the hostname, port, brightness limits or timing, copy `config.example.json` to `config.local.json` and edit it. Local configuration is ignored by Git. These settings configure the **emulator**; firmware settings are documented separately in [firmware/README.md](firmware/README.md).

## ESP controller

[firmware/kitchen-clock.yaml](firmware/kitchen-clock.yaml) is the ESPHome starter, with packet handling and controller state in [firmware/ipixel_clock.h](firmware/ipixel_clock.h). It uses built-in ESPHome components rather than a remotely downloaded custom component.

- ESP32-S3 development board is provisional. Confirm the exact board before flashing; an ESP8266 does not provide the required BLE controller.
- BH1750 uses provisional SDA GPIO8 / SCL GPIO9, address `0x23`, powered from 3.3 V. Confirm these pins against the board.
- Give the panel its specified USB supply. Its current should not run through the ESP's 3.3 V regulator.
- Copy the firmware secrets example and provide Wi-Fi credentials, OTA password and the actual panel MAC. Keep the phone app disconnected while testing ESP control.

See the firmware README for installation, validation, wiring, discovery and the first hardware checks. No board has been flashed. Earlier ESP32 mentions in this repository are commented library examples, so they do not establish the board used in previous projects.

## Dimming and time behaviour

The starting brightness range is **3–80%**, with a logarithmic lux curve reaching its maximum at **500 lux**. A five-second exponential filter smooths the mapped brightness. Writes need a change of at least two percentage points and are limited to one every three seconds, apart from restoring settings on reconnect. Invalid sensor readings hold the last brightness; startup without a valid reading uses the dimmest setting. A sensor with no valid reading for 15 seconds is stale. Place it away from direct panel light.

UTC stays internal; the controller sends local calendar fields to the panel. The default is a 24-hour digital clock, style `0`, without a date. A date rollover or a change in the UK UTC offset prompts a correction immediately, even between periodic corrections. The hardware firmware waits for command acknowledgements and retries missing acknowledgements; the local emulator assumes simulated commands are delivered. Neither simulation nor an acknowledgement measures the displayed second's phase. Whole-second commands and BLE delivery do not preserve GPS/PPS precision.

The development SNTP client validates the response mode, version, leap state, stratum, origin timestamp and receive/transmit timestamps. Its connected UDP socket restricts replies to the configured peer. It is a simple LAN client, without NTS authentication or full NTP clock discipline.

## Checks

```powershell
npm.cmd test
```

The tests exercise real local UDP exchanges with a fake NTP responder, rejected replies and timeouts, the 2036 timestamp rollover, UK clock changes, midnight, holdover, dimming, panel reconnection and the HTTP controls. They do not require the Pi or an ESP.

During initial setup, a query to `pi-gps.home.arpa:123` timed out from this development environment. Live Chrony synchronisation and physical panel behaviour remain unverified.

## Layout and references

| Path | Purpose |
| --- | --- |
| `src/clock.js` | Time source, local calendar fields, packet builders, dimming, simulated panel |
| `src/ntp.js` | UDP SNTP request and response validation |
| `src/server.js` | Loopback-only emulator server and controls |
| `simulator/` | Pixel canvas and workbench UI |
| `test/` | Node built-in test runner, including UDP fixtures |
| `firmware/` | ESPHome configuration, secrets example and C++ helper |

Primary protocol references: [iPixel command documentation](https://github.com/DonKracho/ESPHome-component-iPixel-ble/blob/main/docs/IPIXEL_COMMANDS_DEMYSTIFIED.md), [NTPv4 specification](https://www.rfc-editor.org/rfc/rfc5905), and [ESPHome SNTP](https://esphome.io/components/time/sntp/). These describe implementation choices; they do not confirm the controller in the particular panel you buy.
