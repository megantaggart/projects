# A&D UA-651BLE arrival preparation

Prepared code is ready for a bounded hardware check. No device has been paired,
radio setting changed, clock written or collector service deployed by this work.

## Confirm the delivered variant

A&D lists an older BLE 4.0 UA-651BLE and an ISO-plug-compatible BLE 5.1 model under
the same name. Record the actual label, supplied manual revision, cuff connector
and GATT model/firmware in the NAS profile. The global page describes IHB as
LCD-only; an official regional page also mentions IHB/AFib. These are insufficient
to assert that this particular unit detects AFib or transmits it. The parser never
turns the standard irregular-pulse bit into an AFib result.
[A&D global variants](https://www.aandd.jp/products/medical/consumer/ble_series.html),
[A&D regional model page](https://asia.aandd.jp/product/ua-651ble/)

Both English manuals describe one paired receiver. Pairing another receiver
replaces the first. The older manual says to hold START until `pr`, with an
approximately one-minute discovery window and `end` on success. Follow the
delivered manual's indicators. The monitor retains up to 30 unsent records,
overwriting the oldest when full, and sends them after reconnection. Its built-in
clock is receiver-synchronised and has no user clock setter.
[Current manual, printed pp.10–11](https://www.aandd.jp/products/manual/medical/ua651ble_mdr_en.pdf),
[Earlier manual, printed pp.10–11](https://www.aandd.jp/products/manual/medical/ua651ble_en-1.pdf)

## Prepared interface

`healthdb.blood_pressure` parses classic Blood Pressure Service `1810`,
Measurement `2A35` and Feature `2A49`. It preserves every SFLOAT's bytes, signed
mantissa and decimal exponent. NaN, NRes, infinities and reserved special values
remain unavailable values, never zero. Pressure units remain the transmitted
mmHg or kPa; pulse is bpm. MAP is imported only when the device supplies a finite
value, with device-calculated provenance. No MAP is fabricated from systolic and
diastolic pressure.
[Bluetooth BLS §§3.1,4](https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/BLS_v1.1.1/out/en/index-en.html),
[Bluetooth SFLOAT definition §2.2.2](https://www.bluetooth.com/wp-content/uploads/2019/03/PHD_Transcoding_WP_v16.pdf)

Timestamp, pulse, user ID and status are optional. Date components are preserved;
unknown/invalid time remains unknown. A packet carries no timezone. The adapter
defaults to an unverified clock and never substitutes reception time. Status
presence, feature support and raw bits remain separate: an unsupported feature's
zero bit does not prove a normal result. Body movement, loose cuff, irregular
pulse, pulse-range and position bits are retained when present.
[Bluetooth GATT supplement §§3.33–3.34](https://btprodspecificationrefs.blob.core.windows.net/gatt-specification-supplement/GATT_Specification_Supplement.pdf)

Classic BLS provides no record sequence number. Timestamped full-packet hashes
with an occurrence count provide an explicitly flagged replay identity; identical
same-time measurements cannot always be distinguished. Without a valid device
timestamp, identities stay capture-specific. A bounded connection is not proof
that an entire backlog was delivered.

## NAS boundary and capture limits

Code runs on the existing radio collector, `shackubu.home.arpa`, via WSL SSH.
The dashboard/NAS agent is not the radio target. A verified NAS mount and the
existing NAS-only BlueZ deployment are required before scanning. Default preflight
does not use the radio. The private address, stable device ID, pairing keys,
device replies, raw `.bin` indications, capture JSON and diagnostics stay in
`health-monitor/devices/blood-pressure/` or the existing NAS Bluetooth directory.
No local fallback exists. Console summaries contain fixed status labels only.

Normal capture requires an existing NAS bond. Explicit `--pair` uses a temporary
Just Works agent restricted to the one physically confirmed profile; unexpected
PIN/passkey requests require review. No command changes adapter modes, writes
proprietary characteristics, sets the clock, requests record deletion or installs
a service. CCCD subscription is the only measurement-related configuration write.
Capture selects the controller by its private stable address through the shared
adapter resolver, so an `hci` renumber does not change the selected radio. Bond
verification is restricted to that controller's NAS key directory.
Legacy profiles that specify only an `hci` name still resolve its actual controller
identity before checking keys; an old radio's bond never authorises a new radio.
The scanner/client use Bleak's current `bluez={"adapter": ...}` API.
[Bleak BlueZ arguments](https://bleak.readthedocs.io/en/stable/api/args.html)

BlueZ manages ATT indication confirmations below Python. The callback immediately
flushes original bytes to NAS before decoding, but cannot guarantee a durable NAS
write before that transport acknowledgement. A&D's Japanese manual says confirmed
buffered records are automatically removed. A collector/NAS failure in that narrow
interval can therefore lose a reading; do not claim transactional retrieval.
[A&D original Japanese manual, printed p.24](https://www.aandd.co.jp/pdf_storage/manual/hhc/m_ua651ble.pdf)

## Bounded arrival check

1. Confirm the physical model/manual and correct supplied cuff before setup.
2. Run the preflight and prepare an empty private NAS profile:

   ```powershell
   python tools/check_blood_pressure.py
   python tools/check_blood_pressure.py --prepare-profile
   ```

3. During the delivered manual's pairing window, save a bounded discovery:

   ```powershell
   python tools/check_blood_pressure.py --discover --scan-seconds 60
   ```

4. Review the discovered candidate and update `profile.json` directly on NAS.
   Set its address, the selected radio's `adapter_controller_address`,
   `model_confirmed: true` and the exact `manual_variant`; keep
   identifiers out of local commands and chat. Do not pair a phone app first.
5. Start another physical pairing window and run one bounded paired capture:

   ```powershell
   python tools/check_blood_pressure.py --capture --pair --scan-seconds 60 --capture-seconds 60
   ```

6. Inspect the NAS evidence: verified saved bond, service/characteristic
   properties, model/firmware, feature bytes, original indications, pressure/pulse
   agreement with the display and raw device time. A missing expected standard
   characteristic stops capture. An advertising name alone never confirms identity.
7. Establish the actual clock behaviour before importing timed observations. The
   prepared reader makes no undocumented clock write. An invalid/uninitialised
   clock is an unresolved integration step. A reviewed clock validation may allow
   `parse_capture(document, clock_verified=True)` for that particular capture;
   keep any timezone uncertainty and pre-validation buffered records explicit.
8. Test one missed connection with an ordinary reading, then reconnect for a later
   ordinary reading and verify the backlog on NAS. Follow the supplied manual's
   spacing between measurements; do not fill the buffer for testing. Re-run normal
   capture without `--pair`; no routine button/app transfer should be required.
9. Only after values, time, reconnection and evidence persistence are verified,
   connect the parser to the import pipeline and prepare an automatic collector.
   This preparation does not install or enable one.

## Integration hooks and validation

`parse_measurement(bytes, features=...)` is pure. `parse_capture(document)` returns
the standard observations/issues/metadata/provenance dictionary for
`store.import_parsed`. Use one logical stream per private stable `device_id`.
Retain the complete capture source and binary frames on NAS, back up before/after
imports, and keep reception metadata in source evidence so repeated downloads can
link. Clock promotion of previously imported records needs an audited correction,
not an undocumented overwrite. Shared dashboard mapping should link Systolic,
Diastolic and Pulse to their existing measures; MAP stays a separate measure.

Synthetic tests cover decimal SFLOATs/specials, optional fields, units, status
support, malformed lengths, clock uncertainty, inferred replay identity,
NAS failure and a fake bonded capture preserving full bytes without clock/vendor
writes. Run `python -m unittest discover -s tests -v`. Actual variant, bonding,
clock synchronisation, buffer-clearing trigger and full connection behaviour
remain hardware acceptance checks.
