# VPN acceptance and service boundaries

The default Internet policy requires Nord Double VPN, with no direct fallback.
All five existing cluster hosts have passed required-VPN verification. LAN,
cluster and NAS access remain direct. APT package updates use an isolated direct
update namespace; this does not exempt arbitrary root or HTTPS traffic. Other
updater tools retain the required VPN unless separately assigned a policy.

Each provider endpoint has its own root-private official profile, including its
original CA and exact certificate subject pin. Process restart rotates profiles.
Do not combine differently pinned servers into a single profile or remove name
verification to make fallback connect.

Acceptance covers actual VPN loss/recovery, direct updates during VPN loss,
private-network access and a real profile switch. The Dell and voting servers
have passed real reboot checks. The GPU host retained its running containers and
was not rebooted during this rollout. Existing inner downloader VPN connectivity
and the Audiobookshelf/qBittorrent HTTP endpoints were checked; this is not a test
of a new book playback session or an actual download.

The Kodi voter additionally requires verified idle playback and two distinct
healthy other voters before reboot. Read-only NAS media, GPS time and the Kodi
API must recover afterward. Its explicit local discovery allowance remains
separate from Internet access.

For the Bluetooth voter, infrastructure acceptance checks the powered adapter,
collector process, scoped NAS transport, GPS time and fresh operational status.
It does not substitute for a physical weigh-in. A real reading is still needed
to establish the complete radio-to-database path after the rollout.

Operational capture warnings intentionally remain latched until a successful
real capture/import resolves them. Reboot or VPN acceptance must not clear a
warning, discard backlog or mark the collector fully healthy. Record VPN/boot
acceptance separately from measurement-path acceptance when the latter awaits
the user and a real instrument reading.

Detailed private operational receipts, inventories and recovery configurations
remain on NAS under `review/infrastructure/vpn/`. No provider credentials,
certificate identities, pairing keys, real readings or private inventories belong
in this repository.
