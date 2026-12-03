# Home Assistant alarm integration

The local package and native **Cluster alarms** dashboard are installed on Home
Assistant OS 18.4 / Core 2026.11.3. The user supplied the authenticated browser
session. File editor was used; no HA token was retrieved and no credential was
copied. Private rendered files, the original configuration backup, exact dashboard
URL and live acceptance are on NAS under
`review/infrastructure/monitoring/home-assistant`.

The existing `homeassistant: packages:` mapping retained its ten original entries.
One explicit include was added, pointing to `homelab_alarms.yaml` in the root HA
configuration directory. HA's own configuration check passed before one Core-only
restart loaded the new REST command integration. The operating system was not
rebooted. Existing-key SSH attempts had reached connection refusal on both ports
22 and 22222; they did not reach key authentication or change host trust.

`tools/render_ha_alarms.py` takes a private `wall_url` and emits a package, native
dashboard cards and an include snippet. The generator uses only the standard
library. Its JSON objects are valid YAML and are saved with `.yaml` filenames for
Home Assistant. The generic source contains no live addresses or credentials.

## Behaviour

The package uses the built-in REST command integration for a fixed local GET to
the wall's existing `/api/status` endpoint every 15 seconds, with a five-second
timeout. A trigger-based template block processes the response. Using an action
response instead of a raw REST sensor lets the package keep bounded alarm details
without storing an unbounded snapshot in a diagnostic entity's attributes.

Every poll initialises its response variable before attempting the GET. Timeout,
HTTP failure, malformed JSON, missing fields, an unavailable monitoring upstream,
a response timestamp older than 45 seconds or one over 30 seconds into the future
produces a critical monitoring-link problem. It cannot reuse the previous healthy
response. Unknown VPN/device status with a functioning monitoring link remains
unknown rather than becoming a false communication failure or an all-clear.

Entities include alarm level, critical/warning/unknown counts, monitoring age and
a problem-class binary sensor for the monitoring link. During link failure the
known critical count is one for that link problem, other counts are unavailable,
and stale service details are hidden. All entities refresh after the next
successful poll, including recovery.

The alarm-level entity carries at most 15 problem details by default, configurable
between one and 20. Title/node/source strings are bounded and only allowlisted
fields are retained. All currently active problems are included when within that
limit; the full count and a truncation flag remain visible otherwise. The full
wall retains the complete list. No health measurements, original records or
authentication secrets are part of this protocol.

Native Markdown cards use built-in `ha-alert` status colours and show current
problem details. Built-in tiles show counts with large more-info controls. No
HACS, custom cards, cloud account or MQTT broker is required. The full-wall button
opens the wall as a normal page: an HTTP wall embedded in an HTTPS HA iframe would
otherwise hit browser mixed-content restrictions. No iframe is used by default.

## Live acceptance

All six entities appeared: alarm level, three severity counts, monitoring age and
the monitoring-link problem sensor. The native dashboard displayed the current
collector warning, a healthy monitoring link and 32 of 32 fresh source receipts
at its recovery checkpoint. That count is a point-in-time result; subsequent
adapters and live faults change it.

After the media/downloader observers and updated wall image were accepted, the
final native HA panel showed 36 of 36 fresh sources, link OK, age zero, zero
critical/unknown alarms and two warnings: the retained collector fault and the
existing unauthenticated downloader LAN API. Its coverage text and problem titles
matched the current standalone wall. Neither warning was manually cleared.

For the live disconnect test, only this package's fixed REST command target was
temporarily changed to an unused port on the same private wall address. After
reloading RESTful Command, the dashboard showed a red critical connection alarm,
made warning/unknown counts unavailable and hid old service details. Restoring
the production URL and reloading the same integration recovered the next polls:
link OK, monitoring age zero, one real collector warning and no critical or
unknown alarm at that checkpoint. The shared wall and other HA packages were
not interrupted by this test. The production target is restored.

The display uses a normal HA dashboard with a panel containing the generated
vertical stack. The full-wall button has a bounded icon height. No custom cards,
HACS or iframe are installed. The separate Dell kiosk displays the standalone
wall and does not require HA login credentials; its physical pen test is a
separate acceptance item.

## Repeat installation or recovery

1. Obtain authorised HA configuration management access and identify its version.
   These templates follow the current 2026.12 documentation; older installations
   need their syntax and supported options checked first.
2. Review existing entity IDs and choose a unique prefix if needed. The default
   is `homelab`; HA entity-registry renames or collisions require matching card
   references to be updated.
3. Put the generated package under HA's `packages` directory, merge the include
   into the existing `homeassistant: packages:` mapping, and check configuration.
   Never replace an existing `homeassistant` mapping or duplicate that root key.
   The actual installation instead keeps the package beside `configuration.yaml`
   and uses `homelab_alarms: !include homelab_alarms.yaml`; match the existing
   deployed path when recovering it.
4. Add the generated vertical-stack card to a dashboard. Keep the HA dashboard
   LAN-local and retain the existing authentication policy.
5. Verify fresh, warning, unknown-source and critical states. Stop only a test
   pull path, verify a critical monitoring-link problem within a poll/timeout,
   then verify recovery. Also return stale and malformed synthetic responses.

Eight offline checks exercise YAML parsing and the actual Jinja expressions,
including missing/malformed/stale/future responses, unavailable upstream, unknown
VPN status, recovery-compatible healthy state and bounded problem attributes.
The stale/future/malformed cases are offline tests; live HA acceptance covered
configuration validation, unavailable transport and recovery rather than claiming
every synthetic failure was injected into the live installation.

Official references:

- [REST command responses](https://www.home-assistant.io/integrations/rest_command/)
- [RESTful sensors](https://www.home-assistant.io/integrations/sensor.rest/)
- [Trigger-based template entities](https://www.home-assistant.io/integrations/template/)
- [Native Markdown and ha-alert](https://www.home-assistant.io/dashboards/markdown/)
- [Native tile cards](https://www.home-assistant.io/dashboards/tile/)
- [Configuration packages](https://www.home-assistant.io/docs/configuration/packages/)
