# LAN alarm wall

This is a small read-only display for the shared infrastructure alarms. It uses
the existing Prometheus service inside `homelab-monitoring`; no browser credential
or Home Assistant token is needed. It does not connect Home Assistant itself.

The wall shows critical, warning and unknown states with large selectable problem
rows. Pen presses can open details and filter the list. There are no acknowledge,
silence, restart or other mutation controls. Missing receipts, stale scrape
results, an unreachable backend and a disconnected browser must never retain a
green state. The browser polls every five seconds and marks the view disconnected
after fifteen seconds without a fresh response.

The backend only sends four fixed GET requests to the internal Prometheus API.
Client request parameters cannot select a URL or query. External upstreams,
credentials in URLs, HTTP redirects and proxy environment settings are rejected.
Arbitrary annotations and raw metric/target values are not returned to clients.
The build includes no external assets and no application or medical records.

`tools/render_alarm_wall.py` renders two application-host replicas, internal
Service, disruption budget and ingress policy. The source-only image must first
be imported and the matching code-hash node label applied on eligible hosts.
Updates replace one replica at a time; they cannot surge onto the two occupied
hosts because replica anti-affinity is required.

The initial deployment is on the two hosts with existing guarded NAS access. Its
original LAN endpoint uses a supervised port-forward bound to the inspected
private host address on port 19091. A separate LAN virtual address is now live
and passed serving-host failover acceptance. Continuous observers check that
redundant address. Its scoped policy includes the inspected individual node
CNI/Flannel interface /32 addresses required for translated node-origin traffic.
Private image pins, build manifests, actual addresses and acceptance results are
on NAS in `review/infrastructure/monitoring/alarm-wall-*`.

The image build uses only `Dockerfile`, `server.py` and the three `static` files,
with a registry-verified, digest-pinned official Python base. It performs no build
network operations. Application data and host configuration are never build
inputs. K3s imports the resulting source-only archive; new application hosts need
the same image before receiving its code-hash label.

Validation includes six synthetic backend/state/HTTP tests, JavaScript syntax,
and execution of the actual JavaScript using a synthetic DOM to check stale,
disconnect, recovery, critical and inconsistent-backend behaviour. Live acceptance
checks HTTP responses, replica readiness/spread and the served JavaScript hash.
Physical pen input and visual browser QA remain separate checks.
The independent Dell kiosk and native HA alarm dashboard are now installed.
HA configuration validation and a live unavailable/recovery test passed; see
[HA acceptance](../docs/home-assistant-alarms.md). Physical pen input remains a
separate check. See
[coverage and pending adapters](../MONITORING.md) before treating an empty alarm
list as complete system coverage.
