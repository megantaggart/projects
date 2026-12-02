# Cluster time policy

Every active cluster host uses Chrony with the verified local GPS stratum-1
server marked `prefer`. Two UK internet NTP pools remain available as fallback.
Private server names, addresses, original configurations and observed sources
are recorded on NAS under `review/infrastructure/k3s/time/`.

The client configuration uses `iburst`, short GPS polling intervals, normal
clock discipline, RTC synchronization and startup-only large-offset correction.
The nodes are time clients, not additional LAN NTP servers. K3s and Bluetooth
capture wait for a synchronized clock at startup, but an ongoing time-server
outage does not stop an already-running cluster service.

Internet fallback and return to preferred GPS were tested on a single client by
temporarily removing only that client's GPS source and then restoring it. The
GPS server and other clients were never stopped. This verifies source selection;
it is not a physical GPS-server power-loss or long-duration holdover test.

The configurator is [tools/chrony_node.py](tools/chrony_node.py). Deployment must
preserve the prior configuration on NAS before writing the new one. Never copy
the time server's GPS/PPS configuration onto ordinary clients.

The TerraMaster NAS should use the same time policy for consistent timestamps,
certificates, backups and diagnosis. Its management configuration has not been
changed in this cluster setup; verify the installed TOS interface's primary and
fallback support before applying it. The ESP clock's existing time policy is
also separate from these Linux node changes.

Reference: [Chrony client configuration](https://ubuntu.com/server/docs/how-to/networking/chrony-client/).
