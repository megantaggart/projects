# UB500 Plus arrival and scale migration

Prepare an external USB Bluetooth radio with the label **UB500 Plus**, not the
similarly named UB500 nano. The manufacturer specifies an external adjustable
antenna, USB 2.0 and BLE, but officially lists Windows support. Hardware revisions
must be identified on arrival; no claim of tested Linux compatibility is made
for an unseen dongle. See the [manufacturer datasheet](https://static.tp-link.com/upload/product-overview/2024/202406/20240614/UB500%20Plus%28UN%29_1.0%20Datasheet.pdf).
Use a short shielded USB extension to separate the radio from the computer case
and USB 3 interference; [placement guidance](https://www.home-assistant.io/connectivity/bluetooth/#bluetooth-interference-with-other-devices).

## Prepared switch procedure

1. Keep the existing radio and NAS-backed Bluetooth storage intact. Plug in the
   new adapter, confirm its label/revision and run:

   ```powershell
   python tools/prepare_bluetooth_adapter.py
   python tools/prepare_bluetooth_adapter.py --stage-tplink --confirm-label-ub500-plus
   ```

   Full controller identities and USB IDs stay in the NAS inventory, alongside
   USB descriptor revision, driver, kernel and bounded read-only controller
   capability/version replies. Missing tools or permissions leave fields unknown.
   `bcdDevice` is a USB descriptor revision, not proof of the printed TP-Link
   hardware version; reported HCI/LMP revisions are not a verified firmware image.
   Staging
   refuses absent/ambiguous candidates and does not change the active profile.
   Verify Linux driver/firmware, LE capability and the exact USB revision there.

2. When ready for physical scale setup, activate the reviewed candidate:

   ```powershell
   python tools/activate_bluetooth_adapter.py
   ```

   This backs up the profile on NAS and stops only the scale collector for
   pairing. It deliberately leaves it stopped until the next steps finish.
   No bond/key is copied between radios and no unrelated Bluetooth setting is
   changed. A physical setup window is required for the new radio's bond.

3. Start the bounded setup reader, then hold the scale underside button for the
   normal setup window. Do not remove batteries or reset the scale:

   ```powershell
   python tools/check_withings.py --allow-pairing --complete-setup --scan-seconds 120
   ```

   The existing local application key is retained; do not provision a new one.
   The reader preserves all buffered records and requires the bond on the
   **selected** controller before acknowledging setup. If pairing fails, inspect
   NAS diagnostics; to restore the old profile/service:

   ```powershell
   python tools/activate_bluetooth_adapter.py --rollback
   ```

4. After Ready, resume automatic collection:

   ```powershell
   python tools/deploy_withings_collector.py
   ```

   Selection follows the saved controller address across hci-index changes and
   fails closed if that radio is missing. Recovery and temporary manual mode
   changes check controller identity before mutating an hci index. An old radio's
   bond cannot authorize setup acknowledgement on the new one.

5. Check ordinary weigh-ins in the intended bathroom position, after idle time
   and after collector/host restart. Verify full backlog/counts, exact values,
   source timestamps, deduplication, NAS backups and dashboard last-sync status.
   Test a disconnection/reconnection without resetting the scale. No range or
   overnight reliability claim is established by one nearby connection.

If the adapter exposes USB power/control=auto, review a rule matching its exact
USB vendor and product and verify it remains awake across reboot. The existing
rule for the built-in radio does not automatically cover this USB adapter.
This preparation does not apply a speculative rule before seeing the hardware.
