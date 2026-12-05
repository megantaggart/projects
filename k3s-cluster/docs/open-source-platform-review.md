# Software review for the local service platform

Initial documentation review, 5 December 2026, against the
[agreed platform design](resilient-service-platform.md). These are candidates and
documented limitations, not installed features or results of hands-on testing.
No model selection, migration, service deployment or network change is included.
The owner subsequently selected Telegram for generic remote alerts; deployment
and delivery acceptance remain separate work.

## Assessment

Most of the platform can use existing software. The strongest starting point is
to assess the retained LibreChat, Ollama and local speech stack before replacing
them. The main unresolved integration work is private background phone delivery,
the proactive feed, durable jobs/approvals, portable data exports and safe storage
recovery. No candidate below removes the need for those service contracts.

The home chat's scope is now explicit: household use, file/repository lookups,
machine/folder diagnostics, media continuation and predefined light maintenance.
The owner performs coding and large/complex changes in VS Code, usually using
an online model with local inference as an outage fallback. Evaluate small tool
adapters and Markdown handovers before adding a broad autonomous coding runtime
to the home assistant. Private handover evidence remains in protected local
project storage and is not automatically sent to an external model.

The suggested evaluation options are alternatives, not a list to install:

| Option | Composition | Main trade-off |
| --- | --- | --- |
| A: extend the retained stack | LibreChat, local models/speech, narrow tools and event adapters; Telegram bot for generic remote alerts | Lowest migration cost; full private chat stays local, with a separate simple alert channel |
| B: add one assistant runtime | The same frontend, with Hermes Agent or OpenClaw where it demonstrably supplies missing memory, scheduling and background work | Potentially less custom agent code; adds state, permissions, recovery and frontend integration to prove |
| C: messenger frontend | Private Matrix homeserver, FluffyChat, local push and an assistant bridge | Closest messaging experience; richer AI cards, project hierarchy and voice need integration, and another stateful stack must be operated |

Open WebUI is an alternative to the chat frontend in A/B if testing establishes
a better fit. Avoid operating competing frontends and overlapping assistant
runtimes merely because each has an interesting feature.

## Chat, voice and incoming feed

**LibreChat: first proof-of-fit candidate.** Its documented feature set includes
projects, local model endpoints, tools, memory and rich artifacts. Reuse the
retained installation after identifying its actual version and state.
[Features](https://www.librechat.ai/docs/features),
[artifacts](https://www.librechat.ai/docs/features/artifacts) and
[memory](https://www.librechat.ai/docs/features/memory).

Local STT/TTS endpoints are documented, including a local synthesis route. Private
speech endpoints need explicit allowed addresses. Verify that failure never
falls back to a browser/cloud speech provider, and that sensitive audio is not
retained unexpectedly. The full written answer plus a separate conversational
spoken summary remains a proof-of-fit requirement.
[Speech configuration](https://www.librechat.ai/docs/configuration/stt_tts).

Its current documentation is labelled Latest (dev). Background responses are
opt-in and need a transaction-capable database, such as a MongoDB replica set;
durable approval pauses also need persistent checkpoints. Scheduled chats are
experimental. These capabilities must be matched to a released, pinned version
and tested through process failure. Closing a tab is a different test from losing
the executing worker.
[Background responses](https://www.librechat.ai/docs/features/background_responses),
[scheduled chats](https://www.librechat.ai/docs/features/scheduled_chats).

Agent Channels are beta and currently support only Slack. They do not provide
an existing private Matrix bridge. Closed-app private phone notifications and
an event-driven general feed therefore remain separate integration checks.
[Agent Channels](https://www.librechat.ai/docs/features/agent_channels).

**Open WebUI: alternative frontend.** Its installable PWA is useful, but its docs
explicitly say browser notifications fire only while the app is open. Webhook
notification targets offer an integration route; a PWA alone does not meet the
locked-phone requirement. Offline setup also requires all relevant model and
auxiliary assets to be downloaded. Review its current licence and branding
conditions before any fork.
[App and notifications](https://docs.openwebui.com/getting-started/open-webui-as-app/),
[offline setup](https://docs.openwebui.com/tutorials/maintenance/offline-mode/),
[licence](https://docs.openwebui.com/license/).

**ntfy: notification companion.** A self-hosted server and Android F-Droid client
can use a direct connection without Firebase. This is a promising private delivery
path over the existing LAN/Tailscale access, with links back to conversations.
It is not the complete chat/cards frontend. Test locked-screen delivery, sleep,
reconnect, authentication and battery use on the actual phone. Current server
clustering is explicitly experimental; prefer assessing a simple single active
instance with safe recovery under the agreed few-minute target.
[Privacy and Android delivery](https://docs.ntfy.sh/faq/),
[server configuration](https://docs.ntfy.sh/config/).

ntfy supports a click URL that can open the private chat/event page. Creating
the corresponding conversational context is integration work: sending a push
alone does not make the assistant aware of its underlying event.
[Click actions](https://docs.ntfy.sh/publish/#click-action).

**Gotify: alternative notification companion.** Its self-hosted server exposes
a REST publish API and WebSocket subscriptions, with an Android notification
client. Compare it with ntfy only if it better satisfies actual delivery needs;
there is no requirement to run both.
[Gotify](https://gotify.net/).

**Telegram: selected generic remote alert transport.** An official bot can send
short alerts to the owner's chat at no messaging charge at the intended volume.
Examples include `3D print done` and `Research work complete`. Tens per day
are comfortably within the documented guidance: avoid sustained sending above
one message/second to one chat, 20/minute to a group, or about 30/second for free
broadcasts across recipients. These are rate limits, not delivery guarantees.
[Bot introduction](https://core.telegram.org/bots),
[rate limits and free tier](https://core.telegram.org/bots/faq#how-do-i-avoid-hitting-limits).

The owner must start the bot conversation once. Restrict the adapter to the
approved destination and generic templates; keep tokens in protected local
storage and out of code/logs. No public inbound endpoint is needed for outbound
alerts. Honour throttling/retry delays, bound the local queue and deduplicate
events. Keep all detailed event context in local chat; optional links require
authentication and must not carry credentials. Test Android background delivery
and Bangle.js forwarding. SMS and WhatsApp are excluded from this design.
[Bot API](https://core.telegram.org/bots/api).

**Signal: considered alternative.** Signal provides free end-to-end encrypted
messaging. Community signal-cli explicitly supports server/admin notifications,
but needs regular updates to follow server changes. Telegram's official bot
interface is the preferred KISS fit for the agreed generic-only alert content.
[Signal](https://signal.org/),
[signal-cli](https://github.com/AsamK/signal-cli).

**Bangle.js 2: phone-forwarded watch output.** Espruino documents Gadgetbridge
notifications without a proprietary web service, using the current Android
Integration watch app. Evaluate forwarding Telegram or selected local Android
notifications to the watch, with title/body and vibration. The watch is connected
to the phone by Bluetooth; it does not need Tailscale or an AI client. Test the
specific notification app end to end before marking support accepted. Normal
notification forwarding does not require enabling watch Internet access or
Android intent controls. A watch dismissal must not implicitly clear a system
alarm.
[Gadgetbridge setup and protocol](https://www.espruino.com/Gadgetbridge),
[device support](https://gadgetbridge.org/gadgets/wearables/banglejs/).

**Matrix with FluffyChat: messenger alternative.** FluffyChat provides mobile/web
Matrix chat, and UnifiedPush lists its Android support. A private homeserver and
private push path could supply messaging without public federation. That is a
design option, not an audited configuration. Prove bot identity, attachments,
push routing, voice interaction and useful card/text fallbacks before choosing
it. Spaces/rooms do not automatically implement the requested project knowledge
and authorization model.
[FluffyChat](https://fluffychat.im/),
[UnifiedPush clients](https://unifiedpush.org/users/apps/).

## Optional assistant runtime

**Hermes Agent: evaluate behind the frontend if needed.** Its API can serve
OpenAI-compatible clients including LibreChat, with asynchronous run endpoints.
It also has scheduled jobs and local Markdown memory with searchable sessions.
This is a plausible way to reuse an existing assistant engine rather than write
one. Configure every model/tool provider locally; example cloud subscriptions
and tool gateways are not appropriate defaults for this system.
[API server](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server),
[memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory),
[cron](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron),
[configuration](https://hermes-agent.nousresearch.com/docs/user-guide/configuration).

Its compatible API has upload limitations and a bounded response cache; it must
not become the only archive of attachments or conversations. Broad terminal/file
tools need explicit restriction. One Hermes home must not be shared by competing
agent processes. Test runtime restart, approval persistence and cancellation;
API compatibility alone does not prove all these work through the chosen UI.

**OpenClaw: alternative runtime/gateway.** It documents local model providers,
automation, web access, an Android companion and Kubernetes installation. Its
Kubernetes guide uses a single replica and Recreate strategy, and requires local
or block storage rather than NFS/SMB/CIFS for gateway state. It therefore needs an
explicit storage/recovery design compatible with our protected data rules;
simply mounting the NAS or increasing replicas is not a solution. Prove fully
local voice and Android background behavior rather than assuming them from the
presence of an app.
[Local models](https://docs.openclaw.ai/gateway/local-models),
[Android](https://docs.openclaw.ai/platforms/android),
[Kubernetes](https://docs.openclaw.ai/install/kubernetes),
[cron](https://docs.openclaw.ai/automation/cron-jobs).

Both runtimes need evaluation of scoped standing grants and revocation. Generic
tool approval, a bearer API key, and preference memory are different mechanisms.
The information/control service must enforce owner grants independently of model
instructions. Critical alarms must still work with the entire assistant stopped.

## Supporting services to reuse

| Role | Candidate direction | Boundary or remaining work |
| --- | --- | --- |
| Model serving | Retain Ollama; optionally use LiteLLM routing | Fixed owner-configured model aliases/endpoints, measured concurrency and explicit fallbacks; no cloud defaults. [Routing](https://docs.litellm.ai/docs/routing) |
| Local reference knowledge | Kiwix Server plus a narrow search/read adapter | Keep local source/article IDs and links; test ZIM search quality and selected extraction/indexing. [Kiwix Server](https://get.kiwix.org/en/solutions/applications/kiwix-server/) |
| Public web search | Self-hosted SearXNG API | Sanitized public queries only; defined VPN class, timeouts, source links and offline-unavailable status. [Search API](https://docs.searxng.org/dev/search_api.html) |
| Source retention | Selected article capture; ArchiveBox if its extra functions are useful | Canonical text, URL/time and attachments remain portable; no automatic large video downloads. [ArchiveBox](https://docs.archivebox.io/) |
| Home/device control | Existing Home Assistant APIs and adapters | Narrow tool schemas, fresh measurements, idempotency and authorization at the service boundary |
| Cameras | Frigate events with HA notification integration | Event IDs, deduplication, selected images/clips and authorised recipients. [HA notifications](https://docs.frigate.video/guides/ha_notifications/), [MQTT events](https://docs.frigate.video/integrations/mqtt/) |
| Measurements and alarms | Retain existing monitoring/alarm infrastructure | Deterministic critical rules and delivery; AI adds explanations and routine preferences |
| Optional event wiring | Node-RED only if existing HA/adapters leave a clear gap | Bounded, inspectable flows; avoid another general orchestrator without a concrete need. [Node-RED](https://nodered.org/about/) |
| Offline Git | Native local Git mirrors; Forgejo if a local forge is useful | Include required LFS, submodules, dependencies, images and model assets separately. [Forgejo mirrors](https://forgejo.org/docs/latest/user/repo-mirror/) |
| Offline recovery | K3s image/registry support and retained OS/package inputs | Prove cold start, not just continued operation of cached containers. [Air-gap installation](https://docs.k3s.io/installation/airgap) |
| Edge redundancy | Existing OPNsense ecosystem, independent backup host | Inspect actual NICs, WAN modes and DHCP/DNS topology before selecting HA arrangement. [HA](https://docs.opnsense.org/manual/hacarp.html), [Kea](https://docs.opnsense.org/manual/kea.html) |

For ad filtering, distinguish clean search results, clean extracted article text
and blocking advertisements on visited sites. SearXNG is the search component;
each behavior needs its own acceptance examples. Neither a VPN nor a search proxy
permits private questions, keys or attachments to be sent externally. Retrieved
web content is untrusted input and cannot grant tool permissions.

Prefer reusing an inspected existing database/index over adding another vector
product. Every chosen backend needs an export of canonical content and metadata
to SQLite and/or ordinary files, plus attachments and a tested import path.
An application's native database backup alone does not meet that requirement.

NAS-to-USB writable recovery remains a platform storage project. No search,
agent or backup package provides writer fencing and safe reconciliation merely
by offering a volume mount. Database-specific filesystem requirements apply;
health payloads retain the approved protected NAS/guarded USB restrictions.

## Presentation gaps

Kodi documents image/text notifications, which is a useful baseline. That API
does not establish camera-video PiP over an existing stream. Standard browser
video PiP also has support and user-activation restrictions. Actual automatic
PC/TV behavior needs a device-specific proof, possibly a small registered native
helper. Keep a capability registry and fallback to an image, message or sound.
[Kodi notification API](https://kodi.wiki/view/JSON-RPC_API/v13.5#GUI.ShowNotification),
[browser video PiP](https://developer.mozilla.org/en-US/docs/Web/API/HTMLVideoElement/requestPictureInPicture).

Use frontend-supported artifacts/cards first. Do not embed an unrestricted HA
session or permit model-generated executable HTML to inherit control credentials.
Typed card schemas, approved links and text fallbacks can keep the interface
flexible while preserving the underlying service boundaries.

## Proof-of-fit before selection

Use synthetic data first; preserve retained services until a replacement passes.
This is an evaluation checklist, not permission for disruptive production drills.

- Identify installed versions, licences and durable state; map documentation to
  the actual release. Pin versions and retain images/assets for offline use.
- With all WAN access unavailable, prove owner login, text, mic input, local
  speech, project attachments, source-linked local knowledge and useful cards.
- Prove full text plus concise spoken summary and independent Speak toggle;
  critical alarms must follow their separate agreed interruption policy.
- With the phone locked and chat closed, prove private background delivery and
  correct conversation links, using no public push/AI service for private content.
- Forward the selected Android notification to the Bangle.js watch; verify short
  text/vibration, quiet rules, Bluetooth reconnect and no unintended alarm
  acknowledgement. Show the full event in the same phone/PC chat context.
- Prove new work asks first, grants are scoped/revocable, duplicate messages do
  not duplicate physical actions, and preferences cannot confer authority.
- Exercise file/repository lookup, current machine metrics, bounded folder-size
  diagnostics, audiobook resume and a registered service operation with synthetic
  data. Check ambiguity questions, fresh/source-labelled results and a portable
  Markdown handover for a problem outside the home chat's light-task scope.
- Restart an isolated evaluation worker during a job and during an approval
  pause. Check accurate state, safe continuation/cancellation and no duplicate
  external action; reconnecting a client is only the first recovery test.
- Verify every inference, embedding, OCR, speech, reranking and extraction path
  stays local. Public search uses a separate sanitized egress path.
- Export and restore conversations, preferences, grants, project sources and
  attachments into portable formats; rebuild derived indexes independently.
- Document writer ownership, storage compatibility, backup consistency and
  recovery/data-loss targets for every database and job store.
- Verify registered display/audio capabilities, notification acknowledgements,
  deduplication, quiet rules and independent critical-alarm delivery.

## Proposed refinements for discussion

The agreed big design still fits. Keep presentation, assistant execution and
notification delivery as separate logical roles, even if one package supplies
more than one. Choose one frontend and at most one additional assistant runtime.
Use configuration and existing integrations first, then small adapters/plugins,
then upstreamable changes; maintain a fork only for a demonstrated gap.

The owner has now confirmed that a separate notification app is acceptable,
provided notifications appear and can lead into discussion in the same home
chat service. The phone and PC should share conversations/history with a
screen-appropriate layout. Include Bangle.js watch forwarding as an additional
output. This favours investigating A/B first; a single messenger is optional.
Frontend/runtime selection and implementation order remain open.

Subsequent clarification selects Telegram for plain-text remote alerts, assuming
Internet via one of the available connections. Use local outputs at home;
ntfy/Gotify are optional. SMS and WhatsApp are excluded. Keep the same responsive
phone/PC chat and durable private event context. Routine notifications should
normally be limited to about one per hour, combining additional updates and
leaving them in chat. Critical alarms have their separate immediate policy.
Capacity planning for tens of alerts per day does not imply sending that many
interruptions by default.
