# Prepared Home Assistant alarm integration

This is prepared configuration, not an installed HA integration. No HA login,
token, API call, restart or configuration change has been made. Private rendered
files are on NAS under `review/infrastructure/monitoring/home-assistant`.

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

## Review before installing

1. Obtain authorised HA configuration management access and identify its version.
   These templates follow the current 2026.12 documentation; older installations
   need their syntax and supported options checked first.
2. Review existing entity IDs and choose a unique prefix if needed. The default
   is `homelab`; HA entity-registry renames or collisions require matching card
   references to be updated.
3. Put the generated package under HA's `packages` directory, merge the include
   into the existing `homeassistant: packages:` mapping, and check configuration.
   Never replace an existing `homeassistant` mapping or duplicate that root key.
4. Add the generated vertical-stack card to a dashboard. Keep the HA dashboard
   LAN-local and retain the existing authentication policy.
5. Verify fresh, warning, unknown-source and critical states. Stop only a test
   pull path, verify a critical monitoring-link problem within a poll/timeout,
   then verify recovery. Also return stale and malformed synthetic responses.

Eight offline checks exercise YAML parsing and the actual Jinja expressions,
including missing/malformed/stale/future responses, unavailable upstream, unknown
VPN status, recovery-compatible healthy state and bounded problem attributes.
This does not substitute for HA's own `check_config` and live integration tests.

Official references:

- [REST command responses](https://www.home-assistant.io/integrations/rest_command/)
- [RESTful sensors](https://www.home-assistant.io/integrations/sensor.rest/)
- [Trigger-based template entities](https://www.home-assistant.io/integrations/template/)
- [Native Markdown and ha-alert](https://www.home-assistant.io/dashboards/markdown/)
- [Native tile cards](https://www.home-assistant.io/dashboards/tile/)
- [Configuration packages](https://www.home-assistant.io/docs/configuration/packages/)
