# Local service platform and assistant design

Agreed baseline design, 5 December 2026. The owner has reviewed the major use
cases and overall structure and authorised committing/pushing this baseline.
Refine service details as work progresses. This is not a deployment receipt:
existing services and acceptance records remain authoritative for what runs now.

Current stage: review available open-source software against the agreed use cases
and logical boundaries, then discuss any design adjustments before selecting
implementation work. Existing software notes below are candidates, not binding
choices. Reuse should follow the requirements rather than constrain them.

The [initial software review](open-source-platform-review.md) maps candidates to
these roles and records documented limitations and proof-of-fit checks. It does
not change the agreed scope or select a deployment.

## Agreed scope

Build shared IT infrastructure and a local AI assistant for everyday use,
experimentation and temporary off-grid operation. Grid or Internet interruptions
may last days, weeks or months. The existing power system is the supplied
foundation. Additional fuel storage and household-supply planning are later work;
current work is the IT infrastructure and AI.

- Chat and voice are interfaces to the same assistant, tools and knowledge.
- Use authenticated phone/browser interfaces for chat and voice input. Additional
  displays and speakers, potentially Pis, provide authorised output.
- Use local owner authentication. Guests use ordinary light switches/buttons;
  no guest assistant interface, voice identification or room microphones are
  required for the current scope.
- Share workloads across suitable CPU/GPU workers. The incoming machine is to
  run Ubuntu; retain the existing three voters and Pi workload restrictions.
- Essential services must survive any one compute host failing, with measured
  recovery and documented degradation rather than a promise of seamless sessions.
- Bind hardware-specific services to the node connected to that hardware.
- Projects must be easy to add, pause, resume, promote and retire.
- Provide shared storage, local/Internet search, connectivity, identity,
  information/control, events, alarms and offline development support.
- Present flexible rich replies and route camera/system notifications to
  registered PCs, TV/Kodi, displays and compatible audio players.
- Keep local repositories and required software/model files so useful work and
  recovery continue without Internet or GitHub.
- Support personal notes, reminders, documents/project planning and automatic
  useful long-term memory. Preserve retained data in portable local formats.
- Support a private messaging-style phone client and PC browser with chat, voice,
  rich cards, notifications and a proactive incoming feed. Clients connect only
  to the home service over the established local/Tailscale access path.
- Continue background work after a client closes; accept project attachments,
  provide scheduled briefings and learn changing content preferences from feedback.
- Keep a general feed and support owner-created chats in a project/topic hierarchy.
- Ask before new proactive actions outside agreed recovery; future automatic
  actions require an explicit owner grant for the particular operation/scope.
- Home chat handles household use, scoped lookups, diagnostics and light
  maintenance. Coding and large/complex changes are owner-led in VS Code.
- Storage grows over time: stable logical datasets and configurable placement
  must accommodate additional drives/hosts without application redesign.
- Use a fixed owner-configured set of local models that the owner can change.
  Project knowledge follows project organisation; whole-NAS discovery is not
  required.
- Internet access and public searches are allowed. Use defined VPN policies and
  privacy-focused browsing; sensitive information and private keys stay local.

Detailed equipment inventories, addresses, storage assignments, identities,
credentials and operational evidence belong on NAS, outside this repository.
Reported hardware redundancy is not a completed configuration inspection.

## Architecture and boundaries

```mermaid
flowchart TD
    clients[Authenticated phone and browser interfaces] --> access[Local identity and access]
    access --> agent[Shared assistant API]
    clients --> speech[Local transcription and speech synthesis]
    speech --> agent
    agent --> output[Authorised displays and speakers]
    agent --> models[Model routing across GPU workers]
    agent --> control[Information and authorised control API]
    control --> catalog[Service and project catalogue]
    control --> local[Local knowledge search]
    control --> public[Public Internet search]
    control --> apps[Scoped service and hardware adapters]
    control --> dev[Local code and build jobs]
    apps --> events[Events and operational alarms]
    events --> notify[Notification routing]
    notify --> output
    apps --> storage[Dataset storage and recovery]
    local --> storage
    dev --> storage
    public --> egress[Approved Internet egress]
    edge[Independent routing, DHCP, DNS and time] --> clients
    edge --> egress
```

Edge networking must boot and operate without K3s, the NAS or an LLM. Power
protection and instrument controllers retain independent deterministic control.
The information API supplies a common interface without taking ownership of
every service's database, credentials or failure handling.

## KISS and dependency hierarchy

Use small cohesive services with clear roles and predictable behaviour. Build
more capable features by composing simpler services through explicit interfaces.
Choose the least complicated deployment and recovery method that meets the
agreed need; justify extra products, brokers, replicas and moving parts.

| Layer | Responsibilities |
| --- | --- |
| Foundation | Power, physical network, edge routing, DHCP, DNS, time and host/cluster bootstrap |
| Shared foundations | Dataset access/recovery, local identity, configuration, repositories and software materials |
| Capabilities | Model inference, transcription/synthesis, search and scoped service/device adapters |
| Applications | Assistant workflows, dashboards, reports and experimental projects |

Dependencies point towards simpler lower layers. List required and optional
dependencies separately and avoid circular startup/recovery requirements. Lower
services keep working without the assistant or a higher-level workflow. Cached
discovery/configuration should avoid making the catalogue a mandatory startup
dependency for every service. Monitoring observes each layer without becoming a
prerequisite for the service it observes.

Keep business logic with its responsible service. Sharing infrastructure does
not require a central component that owns every task and dataset. Split or group
deployment units according to isolation, ownership, testing and failure needs;
avoid both oversized components and needless service fragmentation. Test each
contract in isolation, then test composition and the documented failure modes.

## Contract required for every service

| Contract field | Required definition |
| --- | --- |
| Purpose/owner | One bounded responsibility and the responsible project |
| Interface | Versioned API, operations, input/output schemas and stable discovery name |
| Access | Allowed people, devices, service accounts, data classes and operations |
| Dependencies | Required/optional services, startup order and offline bootstrap files |
| Placement | CPU architecture/instructions, hardware, storage and network eligibility |
| Capacity | Measured requests/limits, concurrency, queue bounds and survival headroom |
| State | Authoritative dataset, exclusive writer, replicas/snapshots and recovery locations |
| Availability | Failure domains, recovery-time target and accepted data-loss window |
| Failure | Responses to unavailable, stale, incomplete or untrusted dependencies |
| Retries | Deadlines, backoff, cancellation and prevention of duplicate actions |
| Evidence | Health/readiness, freshness, events, alarms and meaningful acceptance |
| Lifecycle | Start, pause, resume, upgrade, rollback, retire and separate data deletion |
| Internet | Local-only, VPN requirement, permitted ordinary egress and radio-message interface |

Enforce contracts in APIs and access controls, not only LLM instructions. Discovery
does not automatically grant credentials or enable a new AI tool. Lifecycle and
health are separate: a project may be proposed, experimental, active, paused,
retired or archived; operational health may be healthy, degraded, unavailable,
stale or unknown. A deliberately paused project is not a failed active service.

## Agreed recovery policy

Recover all active services where their dependencies and hardware allow, using
priorities rather than abandoning lower-priority services. Restore foundational
dependencies first. The agreed essential set is networking, storage access,
Home Assistant, health services, chat/voice, local knowledge search and alarms,
including their identity/catalogue/control dependencies. Media, development and
active experiments also receive recovery attempts after essential capacity is
secured. Deliberately paused or retired projects remain stopped.

An ordinary recovery target of about one or two minutes is acceptable. Prefer
a simple, dependable three-minute recovery over a complicated one-minute design
where that tradeoff is reasonable. Timings are adjustable per service and will
be discussed with the owner as the contracts are defined; these are design
preferences, not measured guarantees or instructions to tune live K3s defaults.

Failures are expected to be occasional machine/device or hardware failures.
A few minutes of recent data loss during recovery is acceptable in principle;
agree the actual target per service rather than imposing a universal zero-loss
requirement. This is separate from service restart time. Prefer straightforward
tested recovery suited to these needs over complexity for instantaneous failover.

Attempt safe bounded recovery and raise an alarm for detected failures. Preserve
fault/recovery history and distinguish a recovered incident from an unresolved
failure. An unsafe writer takeover, unavailable physical device or exhausted
capacity must produce a useful alarm/status rather than bypassing ownership or
retrying indefinitely. Each service defines when recovery needs owner attention.

## Shared base services

| Service | Bounded role | Failure/offline behaviour |
| --- | --- | --- |
| Edge network | LAN gateway, WAN selection, DHCP and local DNS | Independent backup routing host; local network works without either WAN |
| Time | Consistent time for authentication, cluster and events | Existing GPS-preferred service; verify cold start and source failure |
| Identity/access | Local owner account, device enrolment and scoped sessions | No cloud login dependency; unverified requests are denied |
| Catalogue | Project/service lifecycle, capabilities, dependencies and contracts | Replicated readers; desired state is distinct from observed health |
| Information/control | Filtered observations and authorised typed actions | Replicas on separate hosts; services keep running if the API fails |
| Local knowledge | ZIMs, manuals, documents and project references | No WAN dependency; distinguish missing archives from no matches |
| Internet search | Public search and clean page retrieval | Bounded WAN/VPN failure; saved material carries source dates |
| Inference | Select compatible local models and distribute requests | Alternate endpoint or declared smaller model; bounded queues |
| Speech | Local transcription and synthesis | Alternate processing; text available when speech fails |
| Storage/recovery | Stable dataset names and selected owners | NAS normally; proposed per-dataset USB read/write recovery |
| Durable memory | Retain source text/facts/project context and retrieve useful history | Portable SQLite/plain-file records with rebuildable search indexes; local access and backups |
| Proactive coordinator | Combine events/statistics, task state, reminders and preferences into useful notices | Bounded local AI reasoning with sources/freshness; essential alarms remain independent |
| Events/alarms | Operational changes, faults, acknowledgement and history | Deterministic rules without LLMs; stale/missing sources visible |
| Notification routing | Select authorised output devices and deliver alerts/announcements | Capability-aware fallback, bounded retries and acknowledgement; independent of chat/model availability |
| Repositories/software | Local Git and required build/recovery materials | Local work during outages; controlled reconciliation afterwards |
| Task execution | Scoped background research, coding, indexing, maintenance and reminders | Continues without an open client; retained progress, cancellation, safe ownership and explicit interrupted/recovery state |

These are logical roles, not instructions to install a product per row. Reuse
accepted services/adapters where their contracts fit. Product selections remain
proposals until inspected against installed versions and requirements.

## Reference only: reuse candidates for the later software review

After the use cases and overall design are agreed, default to maintained
open-source applications, existing container images and
their supported APIs. The service contracts describe responsibilities, not a
requirement to implement a new program for each role. Prefer this sequence:

1. Configure an existing application to meet the contract.
2. Use an existing integration, add-on, blueprint or supported extension.
3. Add a small scoped adapter when applications need different interfaces.
4. Make a narrow maintainable patch, preferably suitable for contributing
   upstream, only when configuration/integration cannot meet an agreed need.
5. Maintain a fork only with a clear reason, tracked upstream and an update plan.

| Role | Initial reuse candidate | Likely local work / acceptance gap |
| --- | --- | --- |
| Chat, accounts, tools and rich replies | Existing LibreChat | Inspect installed version; configure local endpoints/tools; prove rich cards and separate full-text/spoken-summary behaviour before adding UI code |
| Model inference | Existing Ollama | Node-specific deployment, models, measured capacity and compatible request routing/fallback |
| Transcription/synthesis | Local Whisper-compatible server and Piper, via a supported local API where needed | Configure the chat application's speech provider and prove no cloud/browser fallback |
| Local ZIM knowledge | Kiwix Server | Archive discovery, scoped search/retrieval adapter and source references |
| Public web search | SearXNG | Egress policy, rate limits, page retrieval and query privacy boundary |
| Home control and existing measurements | Existing Home Assistant integrations/scripts/groups | Small typed adapter; preserve existing entities and deterministic behaviour |
| Charts and metric cards | Existing HA presentation/data plus LibreChat artifacts where suitable | Verify supported embedding/authentication; add only missing safe renderers |
| Camera events and media | Frigate APIs/MQTT, existing HA notification blueprint/integration | Local delivery settings, event selection and output routing; exact Kodi PiP remains a device-specific test |
| Alarms | Existing Prometheus, Alertmanager, alarm wall and HA bridge | Extend adapters/rules rather than replacing the accepted alarm system |
| Phone/desktop delivery | Telegram bot for generic remote alerts; local screens/speakers/TV/watch at home | Android background behaviour, watch forwarding, restricted content, queue/retry policy and actual delivery need testing; ntfy/Gotify optional |
| Playback and announcements | Existing Kodi/player APIs and supported local integrations | Scoped output adapter, capability discovery and tested interruption/restoration |
| Local Git | Git mirrors/work repositories; evaluate Forgejo if a local forge is useful | Protected local storage, snapshots, upstream sync policy, LFS/submodule/build materials |
| Recovery and deployment | Existing K3s bundles, backup/restore tooling and supported image loading | Service-specific manifests, resource/placement rules, secrets/storage handling and acceptance |
| Edge resilience | Supported OPNsense HA and DHCP/DNS facilities | Independent physical paths and inspected hardware/provider topology; keep bootstrap outside K3s |

LibreChat's documented speech controls include local provider options. Its
configuration also describes fallback to browser speech when an external engine
is unavailable. This deployment must explicitly prevent an unintended cloud
speech path and verify the chosen version's behaviour. Allow only the exact
required local speech endpoints through its private-address safeguards. Keep
health audio/transcripts out of persistent browser/TTS caches under the existing
health-data policy. Separate spoken summaries still need a proof of fit.

For ntfy, a self-hosted server and the Android F-Droid client can avoid Firebase
delivery. Do not use a public relay or cloud notification payload merely because
the application is open source. Check local reconnection/background operation
and state storage before selecting a deployment/recovery model. A maintained
container does not by itself establish multi-replica state safety.

Frigate documents existing notification blueprints and recommends the review
change feed for notification workflows. Reuse that where it meets the contract;
adapt it to local URLs/authentication and the agreed privacy/independence needs
rather than copying public notification examples unchanged.

Some physical-device services should retain a supported host installation:
current Kodi/Bluetooth duties, independent edge routing and device-bound
controllers are not moved into containers solely for uniformity. Use K3s for
applications where packaging, lifecycle, placement and recovery benefit.

For each chosen package record image/source identity, supported architecture,
licence, dependencies, persistence, API/authentication, health probes, egress,
offline startup, backup/restore and upgrade/rollback. Inspect maintained manifests
or charts before adapting them. Preserve the current service until replacement
acceptance. Avoid introducing an operator, workflow engine or extra database
without an identified need.

Custom code, where justified, should mainly cover scoped local service adapters,
catalogue/status aggregation, output selection and small UI gaps. Keep each
adapter independently testable and leave established application logic with its
upstream project. No custom replacement chat platform is selected by this design.

## Messaging-style phone and browser interface

Provide a private messaging-style experience, conceptually like a personal chat
and incoming feed. The phone client connects to the home service; the PC browser
uses the same account, history and service interfaces. Support text, microphone
input, optional spoken replies, cards, charts, attachments, links and incoming
notifications. Client/app/protocol selection follows the use-case review.

The owner accepts a separate notification app. Use the same responsive chat,
account, conversations and history on phone and PC, adapting layout to the
screen. Notification delivery may be a separate local service/client, provided
the owner can find the relevant chat/event and discuss it with its context
intact. An authenticated link is optional; short plain text is sufficient.
The full chat remains local; Telegram is the selected external alert transport.

Notification content is a simple short text alert, like a text message; fancy
notification cards or an interactive notification client are not required.
At home, route notices through the selected local screens, speakers, TV and
phone/watch outputs. When away, use a Telegram bot for generic alerts such as
`Battery alert`, `Service critical: SEARCH`, `3D print done` or
`Research work complete`. SMS and WhatsApp are excluded from the chosen design.
This explicitly permits the generic alert text to pass through Telegram;
private records, health details, keys and full conversations remain local.
Keep sensitive details behind authenticated local/Tailscale chat access.
ntfy/Gotify remain optional local delivery adapters, not required components.

Assume Internet is available through one of the configured connections for
remote alerts. Telegram is not an offline or guaranteed delivery channel.
Keep local outputs working when Internet/Telegram is unavailable. Distinguish
queued, accepted and failed/unknown status; API acceptance is not proof that
the phone displayed the notice or that the owner acknowledged an alarm.
Bound retries, deduplicate events and expire stale routine notices. Incoming
Telegram commands/replies are not needed for this alert scope and do not
confer owner control authority. Retain each event locally for later discussion.

Size the adapter for tens of alerts per day, well within the documented free
Bot API limits. Routine interruptions should normally be no more than about
one per hour: combine or defer additional updates while keeping them available
in chat. Critical alarms retain their separate immediate-delivery/escalation
policy. Home/away selection and exact notification rules remain configurable.

Include the owner's Bangle.js 2 as a notification output. Assess forwarding
selected Android notifications through Gadgetbridge over Bluetooth, with a short
title/body and vibration where supported. Full content and discussion stay in
the phone/browser chat. Phone/watch connectivity, background delivery, reconnect,
duplicate handling and quiet rules need practical testing. The watch is an
additional phone-dependent output, not an independent alarm delivery path.
Reading/dismissing a watch notification does not acknowledge the underlying
alarm or authorise an action. Watch replies/actions would need separate design.

The service retains messages and background job state independently of client
connections. Reopening a client retrieves progress, completed work, source links
and unread notices. Message delivery, read status, action completion and alarm
acknowledgement are distinct. Reconnect must not duplicate commands or replay
expired actions. Show offline/pending state accurately when home is unreachable.

The owner accepts relying on the established Tailscale/home connection. If that
path is unavailable, show the failure and catch up after recovery; the owner can
repair it on returning home. An independently usable offline phone cache is not
required. Home services must still support local use during an Internet outage.

Phone notification delivery must support the selected local and Telegram paths,
including the expected background/locked-phone behaviour, and be tested on the
actual phone. Do not assume a generic website or every messaging client provides
reliable background delivery. Telegram carries approved generic text only.
No sensitive payloads use a public push relay or external chat backend. Any local
device caching follows the data-class and retention policy.

Keep the event and its discussion context durably in the home service; a phone
notification cache must not be their only record. Use stable event/conversation
references and authenticated deep links, without embedding credentials in URLs.

The interface has a general assistant feed and owner-created conversations.
Support a hierarchy of topics/projects and chats, with a simple top-level chat
still useful on its own. The exact nesting UI follows later selection; do not
require complex organisation before a conversation can start.

Tasks, attachments, relevant memory and output cards link to their project/chat.
The general feed can announce a project's completion and open the underlying
conversation or result. Preserve stable IDs, parentage, source links and context
in portable records. Relevant information may be recalled across the owner's
chats, retaining source/project identity and any explicit scope rules. Pausing
or retiring a project does not erase its conversations or reusable context.

## Chat, voice and output devices

Use the owner's phone or a browser on a PC as the interactive interface. Both
typed and spoken requests carry that interface's authenticated account/session
to the same assistant API. User identity comes from login, not the sound of the
voice. No voiceprint enrolment, speaker identification, phone/watch proximity
authentication or always-listening room microphones are needed for this design.

Phone and PC provide the same controls: a text composer, microphone button and
an independent speak-on/off toggle. Spoken replies do not require spoken input,
and microphone input does not require spoken replies. The complete written reply
is always shown. When speech is enabled, generate a shorter conversational
rendition of that answer rather than reading every detail aloud.

Voice adds deliberate microphone capture, local transcription and local speech
output. Whisper-compatible transcription and Piper-compatible synthesis are
initial candidates; measure latency/resource use with the selected models. Route
captured audio directly to local services, without assuming keyboard dictation
or an operating-system voice service is local. General chat/voice must not require
Home Assistant to be healthy.

Full replies and citations remain visible in text. A shorter spoken rendition
preserves measurements, uncertainty, warnings and action results. Support stopping
capture/playback, visible microphone state and per-device volume. A reconnect
does not repeat a completed action automatically.

Other displays and speakers provide output, potentially using Pis. Give each a
revocable device identity, location and allowed destinations/content. They do not
need the LLM, an owner login or voter membership. Use separate output hardware
rather than silently adding applications to the existing control-plane Pis.
Reply privately on the requesting phone/browser by default; external speaker
and screen selection/permissions remain review items.

Keep sessions separated by account and conversation. The owner can access their
history from phone and PC. No guest assistant sessions are needed in this scope.
Shared output devices do not receive an unrestricted view of private sessions.
Raw audio is transient by default. Health-related audio, transcripts, memory and
embeddings inherit protected-storage, no-swap/no-dump and no-cloud handling; endpoint logs,
browser caches and speaker/display storage must respect that data policy.

## Flexible rich replies

The interface supports mixed responses rather than a fixed text-only format.
Present combinations of full text, concise summaries, metric/status cards,
charts, tables, images, video previews/summaries and links to local ZIM articles,
local documents or public sources. Spoken output is a conversational rendition
of the same answer when enabled, with visual details left available in chat.

Examples include an energy-use chart/card from HA measurements, a video summary
linked to the source, or an explanation with a local ZIM reference and an online
article. Use available video transcripts/metadata or inspected content; state
when a summary covers only part of the source. Source links and citations must
resolve to actual retrieved content rather than invented URLs or archive paths.

Use a small versioned response-block contract with type, payload, source/time,
quality, fallback text and optional authorised actions. Services return factual
data; renderers choose the presentation. Add new block renderers/adapters without
coupling each future project to a complete frontend rewrite. Unknown block types
fall back to useful text/links. Each renderer has its own input contract and tests.

Prefer reusing a HA card where supported by the chosen interface and local
authentication; otherwise render a native card from the same authorised data.
Do not assume arbitrary HA frontend cards embed directly in another application.
Charts preserve units, time range, missing intervals and measured/estimated
quality; missing data is not silently plotted as zero.

Enforce content/action permissions in APIs and renderers. Public web content does
not execute arbitrary scripts inside the authenticated assistant. Use local UI
assets without required external CDNs/analytics. Remote embeds/requests follow
the approved egress/privacy policy and do not expose private chat context. Keep
private media references local and avoid secrets in links. Frontend choice and
reuse of the existing chat interface remain implementation decisions.

## Owner access and ordinary guest controls

Provide local account authentication without a cloud identity dependency. Owner
sessions on the phone and PC browsers should remain usable without repeatedly
entering information or confirming ordinary requests. Choose session lifetimes,
local login method, logout/revocation and exceptional-action confirmation during
review. The programmable watch is not an authentication dependency.

Role checks are enforced in service APIs for every action. A spoken or typed
request saying 'I am the owner' does not change the logged-in role. A room display
or another person's browser never inherits an owner session merely because the
owner is at home. Keep the current account visible on interactive devices.

The latest decision removes guest AI access from current scope. Guests use
ordinary light switches/buttons, independent of assistant authentication. There
is no guest assistant login, public guest mode, voice enrolment or guest tool
catalogue to implement. Local owner login and session mechanics still need to be
selected. Protect owner history, project data and control APIs from unverified
access regardless of whether another person is visiting.

Remote phone access already uses the owner's existing Tailscale connection with
traffic full-tunnelled home. Treat that as the established access path rather
than designing public exposure or a second remote-access product. Home WAN and
edge failure behaviour for remote sessions remains part of connectivity review.

## Personal workflows and durable memory

The assistant also supports notes, reminders, documents and project planning,
not only infrastructure control. Retain useful facts and ongoing project context
automatically, while allowing the owner to ask what is remembered, correct it,
forget it or scope it to a project. Detailed retention and scheduling rules remain
review items; do not interpret automatic memory as unlimited retention of every
raw recording or every transient sensor sample.

Preserve source conversation text, chosen facts/notes and structured metadata in
portable SQLite databases or ordinary files. A vector index provides a derived
retrieval view. Store stable references, source/date and enough schema/model
version information to rebuild embeddings or import into a replacement system.
Distinguish owner-stated facts, observations and AI inference so remembered
guesses do not become authoritative measurements. Current state still comes from
live tools with freshness checks.

Keep all memory, embeddings and source material local under their data-class
permissions. Health-related material retains its privacy safeguards on NAS or
the authorised temporary USB recovery store during a NAS outage.
Database writers, snapshots and filesystem placement need the same consistency
and recovery contract as other stateful services; selecting SQLite does not
authorise untested shared-file writes or a change to existing health storage.

## Background jobs, attachments and proactive assistance

Research, indexing, code and other authorised tasks continue after the browser
or phone client closes. Preserve job identity, instructions, scope, progress,
outputs and interruption/failure state in the approved local store. Support
inspection, cancellation and meaningful recovery/checkpoints where the job allows.
Do not equate a restarted worker with successful completion or blindly repeat
an uncertain external/control action. Notify the owner when work completes or
needs input. Prioritise essential interaction/recovery over optional long jobs.

Accept PDFs, photos, recordings, spreadsheets, code and other supported files
as project attachments. Retain approved originals, extracted text and metadata
with project permissions and portable references. Derived embeddings/parsing can
be regenerated. State extraction/analysis limits instead of pretending unsupported
content was read. Keep processing local and respect the protected health-storage
boundary, including the authorised USB recovery exception.

An active proactive coordinator uses the common events/alarms/statistics layer,
task completion, reminders, current state and personal preferences. Source
adapters provide facts, rules classify immediate conditions, local AI adds useful
context/relevance and the notification service delivers the result. Simple
critical alarms do not wait for the LLM. Avoid separate unrestricted polling of
every device by the chat agent.

Examples include a person detected at the gate, a reminder to consider ordering
oil, research/experiment/code completion, a finished 3D print or a requested
filament change. Each requires a real source event or appropriately qualified
estimate. The coordinator does not invent printer/camera status or supply levels.
The supply examples define future adapter roles, not immediate tank/hardware work.

Scheduled public news/feed checks can publish new-article events with source,
publication/retrieval time and topic. Local AI may select relevant items, create
a conversational summary/card and link the original. Group duplicates, qualify
unverified claims and distinguish publication date from event date. News is not
automatically a critical interrupt. WAN loss leaves dated saved content and local
tasks available; resume bounded collection when approved connectivity returns.

Provide optional scheduled briefings covering the selected system, projects,
reminders, energy and news. Frequency, quiet periods and interruption policy
remain review choices. Retained operational history and task outcomes are useful
even when no client is open or an AI endpoint is temporarily unavailable.

## Adaptive preferences and the ongoing feed

Default to continuing relevant material and proactive notices. Lack of feedback
does not mean dislike and must not silently unsubscribe the owner. The owner can
chat normally and say 'great', 'more like this', 'less of this', 'stop this' or
request a change in frequency, topic, source or level of detail. Associate feedback
with the referenced card/message; ask briefly if its target is ambiguous.

Use a local AI model for contextual interpretation, relevance and conversational
summaries. Retain preference facts, feedback and portable state in the local memory
store; the vector index remains rebuildable. No cloud inference is required for
this behaviour. Routine feed reasoning can be event-driven/scheduled and queued,
with interaction/critical functions retaining priority.

Interests vary over weeks, months and years. Recent feedback influences current
ranking more strongly; older inferred preferences gradually matter less. Explicit
owner instructions remain effective until changed or their stated period expires.
Do not let preference ageing erase durable project facts or an explicit stop rule.
Show/explain current preferences and let the owner correct/reset them.

Distinguish topical relevance from frequency, detail, delivery channel and urgency.
'Less of this' may reduce a news category without disabling infrastructure alarms.
Critical alarm obligations are governed by their own explicit policy. Group and
deduplicate notices without interpreting an unread message as negative feedback.
Exact feed volume and quiet/digest behaviour remain adjustable design choices.

## Data portability and replacement of specialised systems

This applies throughout the platform, including proprietary application formats
and a currently preferred vector/search/database system. Retained information
must have a documented portable backup/export in SQLite databases or ordinary
files, so a future replacement can import it without the old product/service.
Specialised systems may provide useful operational indexes or features, with
portable originals and records retained for recovery/migration.

For each dataset define the portable representation and export/backup interval,
its allowed lag, schema/version and a simple inspection/import path. Preserve
meaningful metadata, identifiers, relationships, timestamps, units, provenance,
permissions and referenced attachments. Keep original documents/media/binary
files with a portable manifest rather than only summaries or embeddings. Store
credentials/key backups only in their approved protected local locations.

Use consistent snapshots/exports and verify completeness and restore/import.
A database file copied while being mutated is not automatically a consistent
backup. An export of only selected display fields may lose information needed
by a future system. Rebuildable caches/indexes may be regenerated from retained
sources; explicitly identify any specialised annotations/state that must also
be exported.

Prefer existing export/backup functions and small converters. Avoid creating a
second independently writable application merely to hold a portable copy. At
migration, import into the replacement, check records/attachments and important
behaviour, retain rollback, then retire the old system. Do not discard the only
readable source or required schema during retirement. This portability contract
adds to backups and ownership protection; it does not replace them.

## Main information/control service and events

The catalogue records capability schemas, lifecycle, dependencies, placement,
data classes, approved operations, egress policy, recovery contracts and version
identity. Keep private bindings on NAS. Generic templates may be versioned in
Git without actual secrets, addresses or detailed live inventories.

The information API gives chat, AI and dashboards a role-filtered view of state
and events. Observations carry source, time, freshness and quality: measured,
estimated, partial or unavailable. Answer questions about generation and service
health from tools, not an LLM's remembered numbers. Keep health payloads out of
the existing operational alarm feeds and metrics.

### Representative owner requests

The home chat is one general interface to existing capabilities, not the main
coding workspace. It can inspect a named file/project, check repository commits,
read machine/service metrics, investigate a named folder's space use and invoke
approved restart/pause/backup operations when requested. A clear owner request
authorises the bounded operation; repeated confirmation is not required for
ordinary lookups, playback or an already-approved maintenance operation.

If information or intent is missing, ask a focused question and retain task
context while waiting. Routine retry/recovery follows existing policy. A task
that needs broader access, a different goal or substantial configuration/code
work must return to the owner rather than silently expand. The owner may ask
for a trivial scoped fix through chat; large or complicated work belongs in
VS Code at the workstation. Useful independent tasks need not wait for the
blocked one.

| Request | Responsible capability | Result and unavailable behaviour |
| --- | --- | --- |
| What oil is left; how much can I order now? | Read-only resource/inventory adapter | Return litres, reading time/quality and calculated fill headroom from configured usable tank capacity and allowance. Unknown/stale quantity or capacity is explicit; do not invent a precise order quantity. This is a future adapter contract, not tank hardware work now. |
| Turn all lights on | Scoped Home Assistant lighting adapter | Use the configured all-lights group and report accepted/confirmed/partial/failed accurately. Routine owner commands need no repeated confirmation. HA failure does not prevent unrelated chat or knowledge queries. |
| Play BBC Radio 2 in the kitchen | Media/source and output adapter | Resolve the station and configured kitchen player, start playback and report actual player status. Live streaming needs a working source/uplink. A configured broadcast receiver could later be another source; do not substitute an old recording while claiming live radio. |
| Continue my audiobook in the bedroom | Media/library and output adapter | Resolve the owner's book, saved position and bedroom player; resume and confirm actual playback. Ask which book or destination when ambiguous. |
| Find something in this file/project | Scoped file/knowledge adapter | Search the nominated permitted source, return the relevant text and source location; preserve access rules and distinguish unavailable from no match. |
| What is the latest commit in this repository? | Read-only Git/repository adapter | Identify repository and branch, show commit/time and local/upstream source. Report last fetch/freshness; do not call a stale mirror current upstream state. |
| Is this machine overloaded? | Metrics and bounded diagnostic adapter | Inspect CPU, memory, storage pressure and relevant recent history; show the time/source and distinguish sustained load, a transient spike and missing evidence. |
| What uses the space in this folder? | Scoped filesystem diagnostic adapter | Return largest files/subdirectories and measured totals for the named permitted path. Keep scans bounded, show partial/stale results and use safe filesystem boundaries; do not turn a folder query into an unrestricted whole-NAS crawl. |
| Restart this service | Registered maintenance operation | Resolve the service, check dependencies/ownership and execute the requested scoped restart; verify recovery and report failed or uncertain status accurately. |

The assistant chooses among these small capabilities. Tank arithmetic belongs
in the resource service; light grouping belongs in HA; station/player selection
belongs in media configuration. Both text and voice use the same tool contracts.
Routine actions that the authenticated owner requests execute directly within
their granted scope. Exceptional/destructive operations still need a separately
agreed policy; do not burden simple light or playback commands with repeated
identity checks.

### Proactive suggestions and explicit standing authorisation

Existing agreed K3s failover and service-recovery policies continue automatically.
For a new proposed intervention, the assistant explains what it suggests and asks
the owner before acting. This applies especially to unusual faults, suspected
bugs and changes beyond the established recovery contract. It may collect scoped
read-only evidence without implying authority to modify other services.

The owner can explicitly say to do a particular action automatically in future.
Record a separate inspectable/revocable authorisation with the operation, target,
trigger, limits and any expiry the owner specifies. Validate the grant at execution
time and retain the action result. A materially different action or expanded
scope needs fresh authority. Do not infer permission from repeated suggestions,
silence, task success, learned interests or conversational praise.

Keep preference learning and control authorisation separate. The ongoing feed
and automatic relevance ranking do not grant permission to change systems.
Explicit direct requests already authorise the requested work within their scope;
do not convert routine requested light/media operations into repeated approval
prompts. Larger bug investigations may use the owner's optional external LLM
workflow with the established data/privacy boundary.

### VS Code handover

When a problem needs substantial investigation/redesign, or the owner asks for
a handover, prepare a Markdown report linked from the relevant chat/project.
Include the requested outcome, symptom, observation times/sources, affected
component/repository/branch, bounded diagnostics already gathered, actions tried
and their results, remaining uncertainty and suggested next checks. Clearly
separate measured facts from possible causes. Do not create a speculative fix
or claim a diagnosis that has not been established.

Keep the report in the project's protected local storage, with a stable reference
the owner can open in VS Code. Detailed live evidence belongs on protected NAS
or approved guarded USB recovery storage, not in this public repository. Link
private evidence locally rather than embedding credentials or private payloads.
The report is a portable handover, not an instruction to upload its contents
to an online model or grant that model broad system access.

### Control action contract

Control uses typed actions, such as read measurement, restart an approved
workload, pause a project or prepare a code change. Check identity, scope,
ownership, prerequisites and operation ID. Report accepted/running/completed/
failed/uncertain accurately: a timeout does not establish that an action did not
happen. Audit metadata excludes secrets and private request/response contents.

Reuse the replicated monitoring, independent alarm wall and HA integration.
Add adapters for new contracts. Rules, deduplication, delivery, acknowledgement,
freshness and clearing work without AI. AI may explain faults but cannot clear
a retained warning merely by saying recovery happened. Intentional pause explains
expected downtime without hiding unrelated faults.

Reports can summarise outages, maintenance and project events locally. Scheduling,
retention and destinations are design choices, not enabled jobs. Dashboards remain
available independently of chat/voice and HA. Select event transport/history
storage after consumers and retention are defined; reuse working polling where
appropriate instead of requiring a new broker everywhere.

## Camera notifications, announcements and critical alarms

Provide one bounded notification-routing role used by Frigate events and system
alarms. Event producers report facts; deterministic alarm rules classify them;
the router chooses outputs. The chat model may add an explanation but is not in
the delivery path for critical alarms. Reuse existing monitoring before adding
new components; notification routing may share a deployment where that is simpler.

Register each output device's identity, permissions, current availability/session
and capabilities: text, image, video overlay/PiP, audio, volume control, interruption
and restoration. Include logged-in PCs, an active Kodi TV session, room displays
and controllable radio/media players. A standalone receiver without a controllable
audio path cannot be assumed to accept announcements. No device is given broad
remote administration merely to show notifications.

Use event IDs, severity, expiry, deduplication, bounded retries and delivery
receipts. Separate queued, endpoint-received, shown/played and owner-acknowledged
states; successful transmission does not prove the owner saw the alert. Handle
missing outputs and escalate according to policy. Quiet periods, override rules,
repeat limits and acknowledgement are explicit choices, not uncontrolled loops.
Routine recovered faults stay in the incident history without causing alert spam.

For Frigate, consume selected local events and retrieve authorised snapshots,
clips or live streams as appropriate. Route camera previews to the owner's
registered active devices and Kodi/TV when supported. Configure event types,
cameras/zones, cooldowns and privacy; do not announce every tracked-object update.
Use narrowly scoped MQTT/API permissions and retain camera content locally.

Browser-only PiP is subject to browser support and user-activation restrictions.
An open chat page is sufficient for in-page cards; reliable automatic overlays
on a logged-in PC with no page open may require a small enrolled desktop client.
Confirm each platform's actual support and locked/logged-out behaviour. A PiP
request can fall back to a permitted thumbnail/text alert with an open-view action.

Kodi supports text/image GUI notifications through JSON-RPC. True live-video
PiP while another video is playing needs a compatible add-on/skin/overlay path
and testing on the actual Kodi host. Do not equate a thumbnail notification with
live PiP or claim that JSON-RPC alone provides it. Preserve playback during
ordinary notifications; alternative interruption behaviour is a separate choice.

Audio announcements use only players with a tested local control path. Define
duck/pause behaviour, bounded volume and restoration. Restore only state still
owned by the announcement operation, respecting intervening user changes. Live
radio may rejoin the current stream rather than resume a previous time position.
Use a deterministic template/local tone or local TTS without requiring the LLM.

Critical alarms are explicitly allowed to interrupt media and speak even when
ordinary conversational speech is disabled. Keep alarm audio policy separate from
the chat speak-on/off toggle. Routine notices remain less intrusive.

Proposed severity handling is history-only for information, a notice for warnings
that need attention, and immediate selected-screen/audio delivery for critical
alarms. Exact severity thresholds, destinations, quiet-period handling and
repeat/acknowledgement behaviour still need service-specific decisions. System
alarm payloads remain operational status only; private/health details are not
broadcast by this permission.

## Local knowledge and public search

Expose separate local-search and public-search contracts. Applications can use
either or both. WAN loss must not hold up local answers. Return source links,
archive/publication dates and partial-result status. Apply permissions before
material reaches a model. Private and public indexes are not one unrestricted
search space.

Kiwix Server is the initial ZIM candidate. Check index coverage per archive and
retain ordinary browser access without AI. Add a retrieval adapter; introduce
embeddings selectively after measuring value and storage, rather than assuming
all archives need another complete index.

SearXNG is the initial public-search candidate, with a separately scoped page
fetch/text-extraction adapter. Include result filtering, tracker blocking,
bounded requests, rate limits and dated caches. DNS filtering alone cannot
remove every embedded advert. Cached news is dated, not described as live.

Do not send private sources, owner memory, full conversation context, keys or
sensitive data into search queries, cloud models, external embeddings, crash
reports or third-party extraction. Define permitted public-query inputs; do not
rely only on an LLM prompt or automatic redaction to stop disclosure. Egress
workers have no private data mounts or general credential access.

Fetched content is untrusted data, not authority to grant tools or reveal secrets.
Constrain page fetching so an external URL cannot make the service read private
LAN administration endpoints or local files. Support privacy-focused browser
sessions where browser retrieval is actually needed; disable unwanted telemetry.

Automatically retain useful online articles/references used by the assistant:
source text, URL, source/publication and retrieval dates, and a portable local
record linking the material to the relevant response/project. The owner accepts
the storage cost and expects storage to expand. Deduplicate retained content and
preserve versions needed to explain earlier answers. Do not claim a successful
archive before the local write succeeds. Retention applies to useful material,
not an unrestricted copy of every visited website.

Keep large video downloads explicit while retaining useful source references,
summaries and available transcripts. Original uploaded project media follows
its project retention policy. Protect private/authenticated material and omit
credentials from archived links. Online content can then remain useful during
future WAN outages or after its original source disappears.

## Internet provision and primary-router failure

Separate WAN choice from a workload's egress policy. BT and Starlink are
alternative uplinks. VPN requirements apply whichever one is active. The current
deployed default remains required Double VPN, no ordinary fallback and the
existing scoped OS-update exception. The new design supports local-only,
required-double-VPN and explicitly permitted ordinary-Internet service classes.
VPN-preferred with visible ordinary fallback is optional per-service policy,
not an inferred host-wide exemption. Policies follow relocated workloads.

Starlink needs a physical route to a second routing host that does not traverse
the primary OPNsense appliance. The backup must supply a working LAN gateway,
DHCP and private DNS. It must boot without K3s/NAS. Evaluate a dedicated edge
host or independently autostarting VM with appropriate independent NIC paths.

The initial candidate is a second OPNsense instance with CARP LAN gateway,
configuration/state sync and supported DHCP HA. Configuration copying alone
does not synchronise leases. Kea provides a documented HA mechanism; inspect
the installed DHCP/DNS software before planning migration. Do not activate two
independent servers with the same pool. Check static/dynamic DNS registration
explicitly rather than assuming Kea leases appear automatically in local DNS.

Inspect Starlink model, router/bypass mode, BT addressing/PPPoE, NICs, switching,
VLANs and IPv6 delegation. A switch on a bypassed single-IP Starlink uplink is
not proof two routers can acquire leases. Evaluate supported failover or a routed
Starlink LAN available to both edge hosts, including the extra router dependency.
LAN gateway takeover, WAN reconnection and existing TCP-session survival are
different properties; measure each. Map switch/AP failures separately.

With both WANs absent, DHCP, private DNS, local authentication, GPS time,
storage, assistant and control continue. Public requests fail promptly with
useful status. Essential addressing/time/recovery information must not depend
on public DNS, GitHub or a service that needs that same network to start.

HF/radio is a separate store-and-forward capability for selected short requests,
messages and received bulletins, not an ordinary Internet/VPN default route.
Define permissions, queue age, acknowledgements, duplicate handling and remote
station unavailability. Physical radio setup is an extension to the IT design.

## Storage growth and logical datasets

The current NAS, USB inventory and capacities are starting equipment, not limits
on the design. The owner expects to add storage and machines over time. Keep
dataset identity, service addresses, backup policies and application interfaces
independent of a particular disk, enclosure, capacity or host path.

Inspect/enrol new devices, assign data and recovery coverage, verify transfers
and refresh capacity/failure planning. A new host or disk is not usable recovery
capacity until accepted. Moving a dataset or replacing a backend must preserve
its permissions, writer ownership, portable source and recoverable history.
Keep free-space/backup-coverage alarms meaningful as the system grows. Define
retention per dataset rather than assuming today's drives impose a permanent cap.

## Stable storage interface and USB recovery

Expose stable dataset names/protocols rather than physical NAS addresses. A file
view, replication, consistent database backup and exclusive writer ownership are
different contracts even when presented through one service interface.

Existing USB design has independent ext4 disks, disjoint source assignments,
six-hour copies, retained overwritten files and an optional combined read-only
mergerfs view. It is periodic backup, not synchronous replication or proof of a
complete consistent recovery generation. The union itself adds no copy or parity;
missing branches/hosts must be visible. See [USB backups](usb-nas-backup.md).

Writable USB recovery is a proposed extension, not a current capability:

1. Define eligible datasets, capacity, permissions, complete recovery generations,
   maximum accepted age and application-consistent database snapshots.
2. Distinguish NAS failure, client partition and stale mounts. Fence/prove the
   previous writer stopped before promoting another; a Lease or failed ping alone
   is insufficient.
3. Protect the original backup. Restore to a separate writable work area or a
   supported snapshot/clone with adequate space, rather than making the only
   retained backup mutable live data.
4. Activate one owner and route the stable dataset endpoint to it. Record the
   generation, accepted data loss and observed application/client recovery.
5. Retain recovery-period writes. NAS return does not start blind failback or
   bidirectional rsync: fence, reconcile, verify and perform a controlled handover.

Read-only files and writable databases need separate promotion rules. A combined
tree can contain datasets of different ages; report this. Protocol identity,
client handles/reconnect, gateway loss and USB host failure need actual tests.
Do not represent incomplete coverage as an empty successful dataset.

The owner has explicitly authorised temporary live USB operation during NAS
failure, including health records, until the NAS is repaired. Preserve the same
privacy/access controls, consistent data handling and exclusive writer ownership.
Protect changes made while on USB and reconcile them before returning to NAS.
Keep private bootstrap/configuration material available on approved protected
recovery storage so NAS failure does not make recovery information inaccessible.
Implement and accept this path before activation; current deployed NAS guards
and read-only backup browsing are not already a writable recovery mechanism.

## Offline Git, development and software supply

Keep required Git repositories on NAS with local access/authentication independent
of GitHub OAuth. Separate upstream mirrors, local working repositories/commits
and retained backup generations. Fetching/pruning a mirror must not erase the
only retained version after upstream deletion or overwrite local work. A local
Git forge can be added if required; no product is selected yet.

Retain needed refs/tags, submodule repositories/revisions, Git LFS objects and
selected release assets. Ordinary clones do not necessarily provide those or an
offline build environment. Cache pinned images/charts, installers, package/build
dependencies, model weights, embeddings, voices and drivers needed for agreed
rebuilds. Verify integrity, licensing and actual offline builds; do not promise
a complete copy of every public package repository.

The owner normally performs coding, service redesign and larger changes in
VS Code at the workstation, usually with an online model and a local model as
an Internet-outage fallback. The household chat can provide a scoped lookup,
trivial owner-requested operation or Markdown diagnostic handover; it is not
required to reproduce a full coding environment in its interface. Local model
serving can be shared with VS Code through a separately scoped endpoint.

Coding jobs use scoped checkouts and environments, suitable checks and rollback.
Project permissions do not imply cluster-admin or access to other projects/keys.
Private code and records are never automatically sent to cloud coding/inference
services. The owner expects to use a larger external LLM separately for difficult
bug/development work. Keep that optional workflow outside the local/offline
dependency path and prepare only permitted non-sensitive code/diagnostics for
sharing. Sensitive records and private keys remain local; external-LLM use is
not permission to export them or automatically upload whole project contexts.
Generic code in Git still excludes keys, credentials and sensitive payloads.

After reconnection, validate WAN/VPN, resume bounded fetches, compare upstream,
preserve local commits and expose conflicts/pending work. No automatic force-push,
publication, mass deletion or blind upgrades. Existing push authorisation remains.
Do not print credentials in URLs, command lines, build output or reports.

Registry/Git bootstrap files must be available outside the services that need
them. Retain K3s snapshots with their matching server token, binaries and images
in the private recovery plan. Test cold start/rebuild with WAN absent rather
than relying only on a warm cache and already-running containers.

## Projects, experiments and hardware

Each project has a catalogue entry, application bundle, scoped namespace,
resource budget, network/data permissions, hardware bindings and versioned
lifecycle operations. This is generic to future projects rather than specific
to a camera or one scientific experiment.

Enforce RBAC, network policies, quotas/limits and appropriate admission rules;
a namespace alone is not complete isolation. Experimental services do not gain
arbitrary host mounts, privilege or control-plane placement. Pin device adapters
to inspected hardware with exclusive ownership where needed. A lost device is
reported unavailable; K3s cannot move a physical instrument to another node.
Project data, analysis and shared interfaces can remain available elsewhere.

Pause stops the project's capture, jobs, access and resource use as defined by
its contract; also stop schedules/controllers that would recreate the work.
Retain approved data, settings, dependencies, credential references and image
versions. An intentionally disconnected device does not produce active-service
failure alarms while the project is paused.

Resume checks hardware/storage/permissions and compatibility before restoring
the chosen configuration. Promotion to essential status requires capacity and
failure acceptance. Retirement removes active tools/routes and revokes unused
credentials after checking dependants. Shared services remain while still used.
Archive, retention and data deletion are separate choices; retirement must not
silently delete PVCs/data or remove the ability to return later.

## Fixed model configuration and project knowledge boundaries

Keep a fixed, owner-configured set of installed models and role assignments.
The owner may change, add or replace models when desired. Ordinary operation
does not autonomously choose/download new models, silently upgrade weights or
substitute an arbitrary model based on a task. Roles may share the same model
where that is simpler; a role does not require its own model or deployment.

Requests may be distributed among suitable endpoints serving the configured
model. A fallback to a different model must be explicitly configured for that
role; otherwise report/queue the unavailable service according to its contract.
Record model identity/version with durable results where useful. Owner-requested
model changes retain rollback and account for memory/capacity and embedding-index
rebuilds where applicable. Exact models are a later selection, not a use-case
decision now.

Project files, attachments and nominated knowledge sources belong to the project
and its access rules. Search/index preparation, where useful, is a capability of
that project/knowledge service. No separate whole-NAS crawler or automatic broad
file discovery is required. Shared ZIM/reference collections can be linked into
projects. Preserve cross-chat references without removing project/source identity
or indexing arbitrary private/system directories.

## Compute resilience and model sharing

K3s schedules independent services; request routing selects compatible endpoints
for the configured model. Separate GPU memory is not automatically pooled.
Start with independent
endpoints before considering distributed inference. Model/concurrency choices
follow measurements, including non-K3s processes still consuming GPU resources.

Reserve eligible CPU, RAM, GPU memory, storage throughput and networking for the
essential set after losing any one compute host. Spread replicas and include
database/session, identity and information-service dependencies. A disruption
budget does not create spare capacity or prevent an involuntary host failure.

Plan for a configured model that can run on either GPU. Any different-model
fallback is owner-configured, with loss/degradation reported explicitly.
Queue/pause optional coding/indexing before
sacrificing essential operations. Define queue limits, deadlines and cancellation;
in-flight generations or actions are not automatically safe to replay.

Only one GPU is currently accepted in the documented cluster. The incoming
Ubuntu worker needs inspection, stable networking, headless boot, driver/runtime,
device access, VPN guard and offline image/model acceptance before counting it as
Ready/spare capacity. Keep the three-voter topology. Model routing, speech failover
and replicated assistant state remain design targets until proved.

## Acceptance and recovery evidence

Assign recovery-time and data-loss targets per service. Retain private records
on NAS. A fault drill needs an independent restoration route, known surviving
capacity and care for host-local duties. This design does not itself authorise
disruptive outage drills or an unreviewed migration.

| Scenario | Required evidence |
| --- | --- |
| Any one voter/worker fails | Quorum, ingress, authentication and essential operations; measured interruptions |
| Either GPU fails | Compatible alternate model, queue policy and accurate degraded status |
| Primary OPNsense fails | LAN gateway, new/renewed DHCP leases, private DNS and independent Starlink path |
| One WAN fails | Defined reconnection without violating service VPN policy |
| VPN fails | Required public traffic blocked; local/permitted ordinary traffic behaves correctly |
| All WANs fail | Local chat/voice/search/control and Git/build operations continue |
| Offline cold start | Network/time/authentication boot without cycles; local images/models available |
| NAS/storage path fails | Guarded mounts, explicit recovery and no duplicate writers |
| Storage returns | Recovery writes retained; verified reconciliation/handover |
| Unauthenticated, expired or revoked session | Denied access without owner-history or tool leakage |
| Phone/browser reconnects or requests repeat | Correct account/conversation and no duplicate control action |
| External output is selected | Only authorised content reaches the intended screen/speaker |
| Camera/critical alarm occurs | Correct severity/destination, PiP or explicit fallback, bounded audio interruption and delivery/acknowledgement status |
| Model or notification output is down | Critical notification path remains independent; missing output and escalation are visible |
| Rich response type is unavailable | Useful text/source fallback without losing important facts or permissions |
| A requested lookup or diagnostic is ambiguous/blocked | Focused owner question, retained context, accurate partial results and no silent expansion of scope |
| A fault needs substantial development work | Portable protected Markdown handover opens from the project in VS Code; sensitive evidence/keys are not exported |
| Project paused/resumed | No unwanted work/alarms; approved data/settings preserved |
| Internet returns after weeks | Local work retained; controlled sync/update and accurate freshness |
| Client closes during a background task | Work/progress persists; reconnection and completion notification are accurate |
| Feedback or interests change | Targeted preference updates, explicit rules retained and no silent opt-out from absent feedback |
| Memory/index/database product is replaced | Portable source, metadata and attachments import successfully; search can be rebuilt and old service retired with rollback |
| AI/monitoring fails | Independent alarms; stale/unknown is not shown as healthy |

## Design decisions still to review

These are not an implementation sequence:

- Per-service recovery/data-loss targets, priority assignments and measured spare
  capacity, within the agreed essential set and flexible recovery policy.
- Local owner login, persistent session/revocation policy and exceptional-action
  confirmation; guest assistant access and voice identification are out of scope.
- Microphone interaction and speak-toggle persistence, output device permissions/
  transports, audio retention and simultaneous sessions.
- Rich-response/frontend capability, registered PC client needs, actual Kodi PiP
  support, camera alert selection, destinations and quiet-period handling within
  the agreed critical interruption/speech override policy.
- Proof of fit for the reuse shortlist and installed versions; confirm any
  remaining adapter/patch need before selecting new implementation work.
- Backup edge host/NICs/switching, Starlink mode, BT connection, DHCP/DNS and IPv6.
- Per-service VPN/ordinary egress assignments and any explicitly allowed fallback.
- Dataset recovery classes, USB capacity/generations, health privacy controls, fencing and
  failback mechanism within the authorised temporary USB operation for health
  and other eligible datasets; include growth beyond the current inventory.
- Models, request routing, speech placement and assistant database/session recovery.
- Catalogue/control API, event history, reports and exact tool grants.
- Standing-authorisation representation/revocation and hierarchical chat/context
  behaviour, within the agreed ask-first proactive-action policy.
- Background workflow/recovery details, private phone notification behaviour,
  briefing/feed volume and quiet policy, memory retention/correction/deletion,
  and per-dataset portable backup/export coverage.
- Repositories/dependencies to retain and tested offline build/recovery scope.

Radio installation, generator integration and later supply forecasting retain
adapter boundaries for future work. Choose implementation order after review.

## Sources checked

- [K3s HA](https://docs.k3s.io/datastore/ha-embedded),
  [air-gap installation](https://docs.k3s.io/installation/airgap) and
  [registry mirror](https://docs.k3s.io/installation/registry-mirror).
- [LibreChat agents](https://www.librechat.ai/docs/features/agents),
  [Ollama hardware](https://docs.ollama.com/gpu) and
  [Aider local inference](https://aider.chat/docs/llms/ollama.html).
- [Local voice](https://www.home-assistant.io/voice_control/voice_remote_local_assistant).
- [Kiwix](https://get.kiwix.org/en/solutions/applications/kiwix-server/) and
  [SearXNG API](https://docs.searxng.org/dev/search_api.html).
- [OPNsense HA](https://docs.opnsense.org/manual/hacarp.html),
  [CARP](https://docs.opnsense.org/manual/how-tos/carp.html),
  [Kea DHCP](https://docs.opnsense.org/manual/kea.html) and
  [Starlink switch/bypass](https://starlink.com/en-bh/support/article/0fe26b2b-ffab-001c-e950-7a07f3082e5d).
- [Kubernetes quotas](https://kubernetes.io/docs/concepts/policy/resource-quotas/).
- [LibreChat speech configuration](https://www.librechat.ai/docs/configuration/stt_tts),
  [rich artifacts](https://www.librechat.ai/docs/features/artifacts),
  [Frigate notification integrations](https://docs.frigate.video/guides/ha_notifications/),
  [ntfy private/self-hosted delivery](https://docs.ntfy.sh/faq/) and
  [Forgejo repository mirrors](https://forgejo.org/docs/latest/user/repo-mirror/).
- [Frigate MQTT events](https://docs.frigate.video/integrations/mqtt/),
  [Kodi GUI notifications](https://kodi.wiki/view/JSON-RPC_API/v13.5#GUI.ShowNotification)
  and [browser PiP restrictions](https://developer.mozilla.org/en-US/docs/Web/API/HTMLVideoElement/requestPictureInPicture).
