# LAN ingress acceptance

On 3 December 2026 the reserved LAN addresses for the read-only health dashboard
and operational alarm wall passed a controlled MetalLB L2 announcer-withdrawal
test. Existing application URLs remained available. Real addresses, node/MAC
mappings, manifests and complete results are retained on NAS under
`review/infrastructure/ingress/acceptance/`.

## Preconditions and safe restoration

The installed native MetalLB release has one Ready controller and three Ready
speakers on distinct wired CPU application hosts. Images are pinned by digest.
All six directed TCP memberlist peer checks passed before address activation.
No FRR process is installed by this native deployment.

Both tested Services use `externalTrafficPolicy: Local`. Before each withdrawal,
each had ready local application endpoints on at least two eligible announcers.
The initial CPU control-plane host carried Kubernetes' default
`node.kubernetes.io/exclude-from-external-load-balancers` label. Its exclusion was
removed because that host is explicitly an application/ingress host. Both Pi
voters' labels were preserved. Recheck this intended CPU eligibility after server
replacement or K3s upgrades. The generic ingress installer now removes the
default exclusion only after validating a selected workload-enabled host; this
does not alter the Pi voters' exclusions.

`tools/accept_lan_ingress.py` temporarily adds that exclusion to the current
announcer. Before changing it, a separate root systemd timer is armed to restore
the label automatically after 180 seconds if the workstation/controller fails.
The normal path restores the original label state in `finally`, verifies it and
then cancels the timer. Restoration passed and no test timer remained active.

No host, K3s process, GPU process, Docker container, application Pod or VPN was
stopped. This was an announcement reassignment, not a machine power-loss test.
The old announcer remained alive, which also permits existing clients with a
stale neighbor entry to continue forwarding through it during planned failover.
See [MetalLB's L2 behavior and client-cache limitations](https://metallb.io/concepts/layer2/).

## Observed requests and recovery

The final test sampled both services continuously from the WSL workstation,
including the actual label-update call and restoration. Requests read only HTTP
status codes from `/healthz` and the alarm wall's operational `/api/status`.
No response bodies, clinical values or authentication credentials were read.

| Service | Successful samples | Failed samples |
| --- | ---: | ---: |
| Health readiness | 72 / 73 | 1 timeout |
| Operational alarm wall | 73 / 73 | 0 |

The sampling period was about 39 seconds, with parallel requests, a nominal
half-second cadence and a 1.5-second request timeout. The failed health request
took 1.529 seconds. The observed gap between the preceding successful response
and first recovered response was 2.085 seconds; recovery was observed 0.556
seconds after the timeout completed. This is a sampled success-to-success gap,
not an exact measurement of the service's blackout duration or a zero-loss claim.

MetalLB `ServiceL2Status` confirmed that both addresses moved to another eligible
announcer. Both addresses returned successfully after restoration, and both
original application URLs were independently checked from the workstation and
returned HTTP 200. The authoritative status field and local-endpoint eligibility
are described in the [MetalLB API](https://metallb.io/apis/) and
[troubleshooting guidance](https://metallb.io/troubleshooting/).

## ARP observation limit

The test recorded the Windows neighbor cache, which had no entries for these
addresses. A subsequent read-only inspection showed direct, on-link VIP neighbor
entries in WSL's own cache. Therefore the Windows observer could not timestamp
the actual MAC transition. The announcer transition is proven by MetalLB status;
do not present this run as a captured gratuitous-ARP or timed MAC-change test.
A future packet/cache observation should use the actual WSL L2 interface or
another LAN observer. No additional withdrawal was performed once a single-owner
application address was being added.

## Scope of the result

The dashboard addresses can move between hosts with an existing healthy local
replica. A single active stateful application still needs a safe owner handover
and state restore; an L2 address alone does not create another downloader or
Audiobookshelf instance. Physical host loss, established streaming sessions,
router/switch failure and NAS failure were not exercised by this test.
