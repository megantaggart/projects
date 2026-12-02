# Device arrival preparation

Preparation is source-preserving and NAS-only. No device is assumed delivered,
identified, paired, configured or clinically validated because a synthetic test
passes. No new automatic sensor service is enabled by this preparation.

| Integration | Prepared artifact | Arrival gate |
| --- | --- | --- |
| UB500 Plus | Stable controller selection, NAS inventory/staging, reversible scale migration | Verify actual USB revision/driver, bond on selected controller, bathroom/idle/restart/backlog tests |
| Bangle.js 2 | Live-only boot app, parser, bounded NAS capture/read-only export | Firmware/app review, authenticated bond, clock, wear/quality/battery and disconnect checks |
| A&D UA-651BLE | Exact BLS/SFLOAT parser and bounded NAS setup/capture | Supplied model/manual/cuff, display agreement, clock and 30-record buffer behaviour |
| MR60BHA2 | Passive TinyFrame parser/capture, wiring/power/mount plan | Module vs carrier/XIAO kit, 3.3 V vs 5 V power, raw UART vs controller logs, firmware/quality |
| Strip reader | UVC inventory tooling, optical/BOM plan, modular CAD/STLs and fit coupon | Actual strip/model/lot/pad timing, reusable camera, optics/lighting/controls and measured fits |

Start with the individual procedures:

- [USB adapter and scale migration](ub500-plus.md)
- [Bangle watch](bangle2.md)
- [A&D blood-pressure monitor](ua651ble.md)
- [Radar](mr60bha2.md)
- [Strip-reader camera and printed parts](strip-reader.md)

## Host boundaries and preflight commands

ShackUbu has the prepared Bluetooth stack, NAS-backed bond storage and reader
Python environment. The agent hosts the NAS-backed dashboard, optional USB
camera/serial capture and isolated camera tools. The NAS path must be verified
before every real-data write. Device addresses/keys/clock evidence/photographs
and operational handovers belong in NAS profiles/reports, never local examples.
Do not put radio identities, readings or serial identifiers in process arguments.

```powershell
python tools/prepare_bluetooth_adapter.py
python tools/check_blood_pressure.py --prepare-profile
python tools/check_blood_pressure.py
python tools/check_bangle.py --prepare-profile
python tools/check_bangle.py
python tools/install_bangle_remote.py
python tools/check_radar_remote.py
python tools/prepare_camera_tools.py
python tools/check_strip_camera.py
python tools/prepare_device_arrivals.py
```

The bundle command stages a versioned, hash-checked code/docs/hardware snapshot on
NAS and a private readiness record. It does not start services, connect sensors,
flash firmware, install a watch app, activate a radio or create fake observations.
Device-specific preflights can be rerun safely before delivery.

For radar capture from this Windows workstation use
`python tools/check_radar_remote.py --capture --seconds 30` only after completing
the physical gates in the NAS profile. The agent-local `check_radar.py` remains
available inside a staged bundle; no real serial identifier goes in either
command line. Watch installation has its own [arrival procedure](bangle2-install.md).

## Storage, clocks and reliability

Retain raw notifications/UART frames/images before interpretation. Missing time
is unknown, never replaced with import time. Preserve per-device quality/status,
units, stable record identities and provenance so replacement devices can map to
the same dashboard measure without overwriting originals.

The scale's stored backlog is reread and deduplicated on every reconnection.
The A&D monitor retains at most 30 records, and its low-level BLE confirmations
may cause buffer clearing before Python can guarantee NAS durability; see its
documented acknowledgement limit. A standard BLS packet lacks a reliable global
sequence, so repeated equal records require explicitly flagged inferred identity.
The default watch app writes no health-file backlog and therefore has offline
gaps; optional device buffering is prepared but disabled pending an explicit
storage choice. Radar has no assumed historic backlog, subject identity or
clinical-quality guarantee. These are different acquisition properties, not a
single unconditional guarantee of lossless collection.

Arrival acceptance must cover normal capture, comparison with device display,
reconnect/backlog behaviour, controlled NAS interruption, host restart and
coverage at the final physical location. Keep unverified sources out of clinical
alerts; radar/camera estimates remain separately flagged. No new medical
thresholds or AFib interpretation are inferred from retailer product titles.
