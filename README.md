<!-- ha-marketplace:exclude-start -->
<!-- netbird-doc-contract: {"release":"1.4.0-rc.1","endpoints":["/api/accounts","/api/peers","/api/networks","/api/networks/{id}/resources","/api/networks/{id}/routers","/api/peers/{id}/accessible-peers","/api/instance/version","/api/events/audit","/api/reverse-proxies/clusters","/api/reverse-proxies/domains"],"group_router_resolution":"supported","evidence":["mocked-tests","hosted-ci","manual-live"],"distribution":["hacs-default","hacs-custom","manual"],"branding":"included"} -->
# NetBird HA Monitor

<img align="right" src="custom_components/netbird/brand/icon.png" width="56" alt="NetBird">

[![CI](https://github.com/rodion981/ha-netbird/actions/workflows/ci.yml/badge.svg)](https://github.com/rodion981/ha-netbird/actions/workflows/ci.yml) · [v1.4.0-rc.1 notes](docs/releases/v1.4.0-rc.1.md) · [MIT](LICENSE)
<!-- ha-marketplace:exclude-end -->

**English** · [Українською](https://github.com/rodion981/ha-netbird/blob/main/README.uk.md)

Monitor **NetBird Cloud** or a **self-hosted NetBird server** from Home Assistant. See which peers are connected, when they were last seen and which network resources have a connected routing peer.

This community integration is read-only. It does not join Home Assistant to your VPN, change NetBird settings or test traffic between devices.

![NetBird dashboard showing three connected peers, network routing and an expired login](https://raw.githubusercontent.com/rodion981/ha-netbird/main/docs/screenshots/dashboard-en.png)

_Home Assistant dashboard with demo data_

## Before you start

- **Home Assistant 2026.9.3 or later.** The built-in Marketplace requires 2026.11 or later.
- **A NetBird personal access token (PAT)** with read access to the account, peers, networks, resources and routers. In the NetBird dashboard, open **Users**, select your user, then **Access Tokens → Create Access Token**. Copy the token and keep it private.
- **Self-hosted only.** Home Assistant must be able to reach your NetBird Management API over HTTPS.

<!-- ha-marketplace:exclude-start -->
## Install

### Home Assistant 2026.11 and later

[Open NetBird HA Monitor in Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=rodion981&repository=ha-netbird&category=integration)

1. Go to **Settings → Marketplace** and search for **NetBird HA Monitor** or `rodion981/ha-netbird`.
2. Choose **Install**, review the version and community notice, then confirm.
3. Continue in the setup dialog. If Home Assistant requests a restart, follow the prompt first.

### Home Assistant 2026.9.3 through 2026.10.x

[Open the repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=rodion981&repository=ha-netbird&category=integration). Search for **NetBird HA Monitor**, select **Download** and restart Home Assistant.

The integration is in the [default catalog](https://github.com/hacs/default/pull/11339). If it is missing from an older HACS catalog, use **HACS → ⋮ → Custom repositories** and enter the [repository URL](https://github.com/rodion981/ha-netbird) under **Integration**.

### Manual installation

Download a [release](https://github.com/rodion981/ha-netbird/releases), extract it and copy the `netbird` folder from `custom_components` into your own `custom_components` directory (under `/config` on HAOS). Check that `manifest.json` is directly inside `netbird`. Restart Home Assistant. Use one installation method at a time.
<!-- ha-marketplace:exclude-end -->

## Connect your account

If setup did not open automatically, go to **Settings → Devices & services → Add integration** and search for **NetBird HA Monitor**.

- **NetBird Cloud** uses `https://api.netbird.io`. Enter your PAT.
- **Self-hosted NetBird** requires the API origin, for example `https://nb.example:8443`, and your PAT. Leave off `/api` and any path, query or fragment. Use the final HTTPS address because redirects are rejected.
- **Optional self-hosted settings** include a separate dashboard origin for device links and a PEM CA certificate bundle for a private certificate authority. Never paste a private key. Private LAN and IPv6 ULA addresses are supported. Loopback, link-local, unspecified and multicast addresses are blocked.

Each entry represents one account. Multiple accounts are supported. You cannot add the same account twice or switch an existing entry between Cloud and self-hosted. Setup checks the account and peers. Self-hosted setup also checks the network list and the resources and routers of each returned network.

## What you can monitor

- **Account** · Total and connected peers, networks, total and enabled resources, total and enabled routers.
- **Peer** · Connection, last seen, IP address, accessible peers, last login, SSH, ephemeral status, login expiry and approval required when supplied. Enable IPv6, hostname, DNS label and operating system on the device page if needed.
- **Network** · Total and enabled resources and routers, plus the number of connected routing peers. A peer selected directly and through groups counts once.
- **Resource** · Address, type, enabled status and **Routing available**.

### How to read the states

**Connected** means the peer is connected to the NetBird Management Service. A failed API poll makes the affected entities `unavailable`. Use `off` for disconnection alerts and handle `unavailable` separately.

The **Connected peers** sensor counts confirmed connections. If none are confirmed and some states are missing, it shows `unknown`. An empty list or a list of explicitly disconnected peers gives `0`. Missing dates stay unknown.

**Routing available** is `on` for an enabled resource with at least one confirmed connected routing peer. It is `off` if disabled, if there are no enabled routers, or if a complete lookup finds no connected routing peers. Incomplete data gives `unavailable` unless a connected path is already confirmed. Check access policies, DNS and actual traffic separately.

The **Accessible peers** sensor reports the server value. The [NetBird v0.85.1 peer list](https://github.com/netbirdio/netbird/blob/v0.85.1/management/server/http/handlers/peers/peers_handler.go) always supplies zero for this field. Do not use it to detect isolation.

### Peer Security & Network Health

These features are included in `v1.1.0-rc.2`. The stable release is [v1.0.6](https://github.com/rodion981/ha-netbird/releases/tag/v1.0.6).

- Account sensors count expired logins, pending approvals and peers reporting disabled firewall management among peers visible to the token. Each exact total is `unknown` if any visible peer's corresponding value is unknown. A collection problem sensor reports peer and topology collection failures and the number of incomplete topology sections in its attributes.
- An optional, disabled-by-default setup settings snapshot shows its capture time and selected login, inactivity, automatic update and post-quantum settings. It is captured at setup or reload, not refreshed during normal polling.
- Each network reports the number of distinct applied policies, whether enabled resources have an explicitly empty policy set, and whether routing redundancy is lost. Redundancy loss means fewer than two connected candidates among at least two distinct configured candidates; incomplete membership or connection data makes the result unknown. A nonempty policy set does not prove resource coverage. Connection refers to the Management Service and does not prove reachability.
- Optional peer diagnostics, disabled by default, report `disable_dns`, `disable_client_routes`, `disable_firewall` and `server_ssh_allowed`. The last is distinct from the existing SSH setting. A default `false` from older or unknown client versions is treated as unknown. These flags do not prove protection or reachability.
- Missing peers remain unavailable and keep their registry settings indefinitely. In Repairs, follow the local account and candidate device links. Verify each deletion as a NetBird administrator before confirming the entire list. Cleanup requires ten further successful polls. Reload, a changed peer list, a failed peer or topology refresh, incomplete router data or a direct router conflict cancels consent. During uncertainty, `collection_problem` reports `peer_visibility_incomplete` and security totals and redundancy are unknown. Peer counts describe visible peers only. Partial access loss without prior inventory can go undetected.

The request budget is one peer request per 60 seconds and `1 + 2N` topology requests per five minutes. Settings are captured during the existing account request at setup. See the [release notes](docs/releases/v1.1.0-rc.2.md).

## Advanced Monitoring

In `v1.2.0-rc.1`, open your NetBird entry's **Configure** dialog under **Settings → Devices & services**. Each account starts with all optional monitoring disabled. Saving changes reloads that entry. Initial setup still uses the same credentials and checks.

| Option | Entity and meaning |
| --- | --- |
| Peers for visible map monitoring | One **Visible peer map count** per selected peer, up to five. The map can include offline peers. An empty map is ambiguous and appears as unknown. The existing **Accessible peers** sensor still shows the field reported by the bulk peer list. |
| Show refreshed account settings | **Refreshed account settings** shows when the allowlisted policy was captured. The setup snapshot remains a separate entity. |
| Estimate SSO deadlines | **Estimated SSO login deadline** uses the last login. **Estimated SSO inactivity deadline** uses last seen for a disconnected peer. They require SSO registration, both policy flags, a positive duration and a reported timestamp. Estimates can change as peer or account settings change. |
| Compare clients with the account's pinned version | **Peers differing from the pinned client version** counts versions both ahead of and behind the account's explicit SemVer pin. The `v` prefix and build metadata are ignored. `latest`, `disabled`, missing versions, and known incomplete peer visibility yield unknown. |
| Monitor the self-hosted Management version | **Management version** is a read-only update entity. When the server omits the latest version, update status is unknown. The server can contact NetBird package infrastructure and GitHub on a cache miss. |

Each selected map adds one GET per 15 minutes with at most two requests running concurrently per entry. Settings, both SSO estimates and the fleet comparison share one account GET per six hours and reuse the account response from setup. Self-hosted version monitoring adds one GET per 12 hours. Maps and Management version run an initial background check after setup or reload. An optional request failure does not affect core peer or topology monitoring. Expired or failed settings snapshots are withheld from dependent entities.

## Audit Events

The [`v1.3.0-rc.2` candidate](https://github.com/rodion981/ha-netbird/releases/tag/v1.3.0-rc.2) adds **Monitor audit events** under the account's **Configure** dialog. It starts disabled. Enable it with a service-user PAT permitted to read Events. The integration performs one background GET after loading and one GET every 15 minutes while polling is enabled. Permission or endpoint failures leave the core monitoring available.

The first successful collection establishes a silent baseline. The account's **Audit event** entity publishes selected peer enrollment, deletion, login expiry and approval events, plus policy and network changes. Each event contains the allowlisted NetBird activity code, event ID and source timestamp. Actor data, target identifiers, descriptions and metadata are discarded. Home Assistant Recorder can retain the published fields.

The response is limited to 8 MiB decompressed and 10,000 rows. Home Assistant stores up to 2,048 event IDs and timestamps per account. The **Audit history gap** sensor flags loss of overlap, ambiguous history boundaries, potential delivery interruption across restart and bursts exceeding 32 published events per poll. After loss of overlap, the integration establishes a new silent baseline. Failed refreshes leave the checkpoint intact. Delivery is best effort because NetBird supplies a bounded window without a cursor.

## Reverse Proxy monitoring

Enable **Reverse Proxy monitoring** under the account's **Configure** dialog. It starts disabled and uses the existing PAT on NetBird Cloud or your self-hosted Management server. The PAT needs read access to Services. Home Assistant displays counts for visible and online clusters, connected proxies, custom domains and unverified custom domains.

The integration checks each list once in the background after loading, then polls clusters every five minutes and domains every six hours. Without the option, it sends zero Reverse Proxy requests. A missing cluster `online` field leaves the online count unknown. Domain verification reflects the status recorded by NetBird. Current DNS, TLS, and backend reachability require separate checks. The integration keeps only aggregate counts. [NetBird Services API](https://docs.netbird.io/api/resources/services) · [NetBird custom domains](https://docs.netbird.io/manage/reverse-proxy/custom-domains)

Older self-hosted releases may omit the cluster endpoint or return only active clusters. The total always counts the rows visible to this account in the API. [Self-hosted 0.65.0 routes](https://github.com/netbirdio/netbird/blob/v0.65.0/management/internals/modules/reverseproxy/manager/api.go#L23-L39) · [Self-hosted 0.71.0 handler](https://github.com/netbirdio/netbird/blob/v0.71.0/management/internals/modules/reverseproxy/service/manager/api.go#L181-L212)

## Single card or full dashboard

**For an existing dashboard**, copy the [English card](https://github.com/rodion981/ha-netbird/blob/main/examples/netbird-card.yaml) or [Ukrainian card](https://github.com/rodion981/ha-netbird/blob/main/examples/netbird-card.uk.yaml). Edit the dashboard, choose **Add card → Manual**, paste the entire YAML into the card editor and save. No manual `entity_id` settings are needed.

The card lists up to five peers per account, prioritizing peers without a confirmed connection. Resource and router counts show enabled / total.

<img src="https://raw.githubusercontent.com/rodion981/ha-netbird/main/docs/screenshots/card-en.png" width="420" alt="Standalone NetBird card showing account totals and peer status with demo data">

**For a separate dashboard**, you can also enable IPv6, hostname, DNS label and OS sensors on a peer’s device page. Online and offline peers are sorted by name. Warnings include expired logins, pending approvals and unknown or unavailable connections. Only positive accessible-peer counts and enabled SSH or ephemeral flags are shown.

Choose the [English YAML](https://github.com/rodion981/ha-netbird/blob/main/examples/netbird-dashboard.yaml) or [Ukrainian YAML](https://github.com/rodion981/ha-netbird/blob/main/examples/netbird-dashboard.uk.yaml). Create a **new, empty dashboard**, enter edit mode and choose **⋮ → Raw configuration editor**. Paste the raw YAML and save. Pasting the file into an existing dashboard replaces its configuration.

The native Sections dashboard uses `netbird_key` to find entities, groups summaries by account and respects custom device names. No third-party cards are required. Dashboard examples are updated separately from the integration.

Device pages link to NetBird Cloud or the dashboard origin you provided. Self-hosted links are omitted if that field is blank. Dashboard routes can change independently of the API.

## Updates and cleanup

- Peers refresh every **60 seconds**. New peers appear automatically. Renaming a peer preserves its identity.
- Networks refresh independently every **5 minutes**. A normal refresh makes `1 + 2N` requests for `N` networks, with up to six simultaneous requests. A failed resource or router section leaves the corresponding totals unavailable.
- Missing objects become unavailable. For networks and resources, cleanup requires ten successful observations of absence. Failed polls and missing sections do not advance the relevant counter. A return resets it. Reloading or restarting can delay cleanup.
- Ambiguous ownership prevents removal. For blocked peer cleanup, check **Settings → System → Repairs**.

## Troubleshooting

- **401 or expired token.** Reauthenticate with a PAT for the same account. For planned rotation, use **Reconfigure**, confirm that data refreshes and then revoke the old token. Reconfigure also updates self-hosted addresses and the CA bundle.
- **403 or 404.** Check permissions for the requested data or verify the API origin and endpoints. Neither status alone indicates an expired PAT.
- **429.** A `Retry-After` cooldown applies to requests using the same API origin and PAT, including scheduled polls, manual refreshes and setup retries. The shared cooldown uses a 60-second minimum and a 24-hour maximum. A nested 429 stops the topology batch.
- **Connection, TLS or server error.** Check DNS from Home Assistant, the certificate chain and server availability. Polling resumes automatically after temporary failures.
- **Unexpected results.** Download diagnostics from the integration entry. [Report an issue](https://github.com/rodion981/ha-netbird/issues) with your versions and steps to reproduce. Never share credentials, private URLs or raw responses.

## Privacy and account removal

The PAT is sent only to the configured API over HTTPS. Home Assistant stores the PAT and any custom CA in the config entry. Protect backups. Recorder can retain enabled sensor values including IP addresses, hostnames and resource addresses. Diagnostics contain aggregate counts, deployment type, CA presence, version and refresh information. Review exports before sharing.

To remove an account, delete its entry in **Settings → Devices & services**. Revoke its unused PAT in NetBird. Removing the software does not erase existing history or backups.

## Upgrade or uninstall

Back up Home Assistant before upgrading. After publication, select [`v1.4.0-rc.1`](https://github.com/rodion981/ha-netbird/releases/tag/v1.4.0-rc.1) explicitly in HACS to try this release candidate. On 2026.11 and later, use **Settings → Updates**. On earlier versions, update through HACS. For a manual upgrade, replace the integration folder with the new release and restart. Follow any restart prompt under **Settings → System → Repairs**.

After removing all accounts, uninstall the project from Marketplace or HACS. For manual installations, remove only `custom_components/netbird` and restart.

<!-- ha-marketplace:exclude-start -->
## API and development

The integration uses five core [Management API](https://docs.netbird.io/api/guides/quickstart) endpoints and three opt-in endpoints.

- `GET /api/accounts`
- `GET /api/peers`
- `GET /api/networks`
- `GET /api/networks/{id}/resources`
- `GET /api/networks/{id}/routers`
- `GET /api/peers/{id}/accessible-peers` (selected peers only)
- `GET /api/instance/version` (self-hosted Management monitoring only)
- `GET /api/events/audit` (audit monitoring only)
- `GET /api/reverse-proxies/clusters` (Reverse Proxy monitoring only)
- `GET /api/reverse-proxies/domains` (Reverse Proxy monitoring only)

Group membership comes from the peer list. Legacy Routes, MSP tenant selection, discovery, mTLS and traffic metrics are outside the scope of this integration.

Requests verify TLS and have a 10-second timeout. DNS preflight has its own 10-second deadline. Each decompressed response is limited to 32 MiB. Lists require HTTP 200 and unique object IDs within each section. Network IDs must be a single URL-safe segment using ASCII letters, digits or `._~-`, excluding `.` and `..`.

Development requires Python 3.14.2 or later. Run runtime tests on Linux or WSL. See the [contribution guide](CONTRIBUTING.md), [quality checks](docs/QUALITY_SCALE.md) and [security policy](SECURITY.md). The [September 2026 Cloud check](https://github.com/rodion981/ha-netbird/actions/runs/36159603786/job/108170984157) verified API shapes at that time only.

The NetBird logo is from the [official press kit](https://netbird.io/press).
<!-- ha-marketplace:exclude-end -->
