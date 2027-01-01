# Changelog

All notable changes to this project are documented here. The project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.3.0] - 2027-01-01

### Added

- Account-level peer security and collection health sensors, network policy and routing redundancy indicators, and bilingual dashboards with standalone NetBird cards.
- Optional peer maps, account settings refresh, estimated SSO deadlines, pinned client version comparison, and self-hosted Management version monitoring.
- Opt-in audit events with a silent initial snapshot, bounded deduplication, and a history gap diagnostic.

### Changed

- Peer registry cleanup requires confirmation in Repairs and ten subsequent successful polls. Uncertain visibility or incomplete topology can cancel cleanup.

### Fixed

- Apply a shared API cooldown per origin and PAT, cancel pending refreshes on unload, and load peers while the initial topology request runs in the background.
- Recognize SemVer prerelease and build metadata in client versions. Avoid recurring audit gap warnings for unchanged windows.

## [1.3.0-rc.2] - 2026-12-25

### Fixed

- Honor a shared `Retry-After` cooldown per NetBird API origin and PAT across scheduled polls, manual refreshes, and setup retries.
- Cancel and drain pending refresh requests during unload and reload.
- Load peer entities before the first topology poll completes while preserving the request budget.
- Avoid repeated audit history gap warnings for an unchanged window with older IDs outside the local checkpoint.

## [1.3.0-rc.1] - 2026-12-25

### Added

- Opt-in audit polling with one Home Assistant event entity and a gap diagnostic per NetBird account. The first snapshot is silent. A bounded local checkpoint suppresses replay after reload and restarts.
- Only selected activity codes, the source event ID and the source timestamp are published. Audit requests and event delivery have separate limits.

## [1.2.0-rc.1] - 2026-12-23

Advanced Monitoring for Home Assistant 2026.9.3 or later. This candidate retains the fixes from 1.1.0-rc.2.

### Added

- Per-account options for visible maps of up to five selected peers, six-hour account settings refresh, estimated SSO login and inactivity deadlines, and client version comparison with an explicitly pinned NetBird account policy.
- Read-only Management update entity for self-hosted deployments. NetBird can make outgoing version lookups when this option is enabled.
- Optional polling starts disabled. Pollers use the existing HTTPS client and keep permission, rate-limit and other failures separate from core monitoring.

## [1.1.0-rc.2] - 2026-12-23

### Fixed

- Recognize NetBird client versions with SemVer pre-release identifiers and build metadata, including mobile builds such as `0.83.2+e1b317a4c`. An explicit `false` from a supported client now contributes to the firewall diagnostic and account total. Missing or invalid flags remain unknown.

## [1.1.0-rc.1] - 2026-12-23

Peer Security & Network Health. This release candidate requires Home Assistant 2026.9.3 or later.

### Added

- Peer security totals, opt-in client diagnostics and an opt-in account settings snapshot captured during setup or reload.
- Network policy counts, a warning for enabled resources with no applied policies, routing peer redundancy and collection health. Routing signals use the Management Service's peer connection state.
- Bilingual native dashboards with security and network health indicators, plus standalone auto-discovery cards with up to five peers per account.

### Changed

- Retain missing peers until an administrator confirms the current account and candidate list in Repairs and ten further successful polls verify continued absence. Report uncertain visibility and check parent inventories during self-hosted setup and reconfiguration.

### Fixed

- Treat differences between a network's reported resource or router IDs and the nested response as incomplete sections.

## [1.0.6] - 2026-12-17

### Fixed

- Report unknown when no connection is confirmed and at least one peer has no connection state.
- Reject partial HTTP responses, duplicate topology IDs and unsafe network path segments before treating an inventory as authoritative.
- Bound DNS preflight, response size and retry delays. Report rate limiting in setup and reject malformed credentials before sending a request.
- Preserve devices with ambiguous registry ownership, release stale tracking data and allow refresh listeners to unsubscribe safely.

### Performance

- Index current entities by ID, reuse routing results within a network and limit topology work to six workers even for large inventories.

### Documentation and UI

- Clarify entity behavior and recovery in English and Ukrainian. Add icon mappings for entities without native device classes and use the official 256×256 NetBird icon.

## [1.0.5] - 2026-12-17

### Fixed

- Resolve group routers with an empty `peer` field without treating it as a missing device.
- Treat NetBird's Go zero time as unknown for peer timestamps, including last login.
- Keep peer polling available when an optional timestamp overflows during UTC conversion.

### Documentation

- Explain why the bulk accessible peer count in NetBird v0.85.1 cannot establish isolation.

## [1.0.4] - 2026-10-20

### Fixed

- Point the Home Assistant documentation link to this integration's repository and setup instructions, as requested during HACS review.

### Changed

- Document installation from the HACS default catalog in English and Ukrainian after acceptance in hacs/default PR #11339 on 20 October 2026; retain custom-repository and manual installation as alternatives.

## [1.0.3] - 2026-10-12

### Fixed

- Suppress private transport details and unexpected nested failures in topology debug logs.
- Cancel and drain sibling topology/config-flow requests before returning on failure or cancellation.
- Honor valid HTTP 429 Retry-After seconds and HTTP dates without shortening normal polling; nested rate limits retain the last snapshot as unavailable.
- Separate account summaries and respect user-defined device names in both dashboard examples.
- Report self-hosted DNS failures as connection errors and non-ASCII CA input as a certificate form error.

### Validation

- Add regression tests for exception privacy, request cleanup, retry hints, multi-account dashboard rendering, custom names, and self-hosted form errors.
- Existing dashboards require a separate YAML update; entity/device identifiers and config-entry version remain unchanged.

## [1.0.2] - 2026-10-06

### Fixed

- Preserve active Network and Resource entities during peer cleanup, including after reload.
- Revalidate stored self-hosted API hostnames and reject blocked DNS answers in the actual connection resolver before opening a socket.
- Close owned self-hosted HTTP sessions after flow validation, failed setup, and unload; keep transient DNS failures retryable.
- Refresh peer names/client versions and resource names without changing identifiers or user-defined names.
- Use the current device registry ownership field during topology cleanup.
- Align HACS display metadata and tests with NetBird HA Monitor; use deployment-neutral reauthentication and error text.

### Validation

- Add regression coverage for cross-coordinator cleanup, DNS changes, private dual-stack resolution, session ownership, and metadata updates.
- Existing live NetBird and frontend evidence limitations remain explicitly documented.

## [1.0.1] - 2026-09-28

### Fixed

- Keep dashboard discovery metadata available when peer, network, or resource entities become unavailable, so transient API failures no longer hide existing rows.

### Added

- Responsive English and Ukrainian native dashboard examples with separate Overview, Peers, Networks, and Network resources sections.

## [1.0.0] - 2026-09-27

### Added

- Explicit NetBird Cloud and self-hosted deployment profiles.
- Self-hosted HTTPS API and optional dashboard origins with optional PEM CA trust.

### Security

- Authenticated requests reject redirects, keep TLS verification enabled, and never infer an API or dashboard origin.

### Compatibility

- Existing version-2 entries migrate to an explicit Cloud profile without changing account, device, or entity identity.
- Self-hosted setup validates the complete consumed read-only API contract.
- A protected disposable NetBird `0.79.0` lifecycle test covered setup, loading, polling, reload, reauthentication, reconfiguration, private-CA trust, TLS rejection, and redirect rejection. The non-empty self-hosted peer case remains a documented evidence limitation.

## [0.3.0] - 2026-09-26

### Added

- Peer group membership from the existing bulk peer response, without an additional groups request.
- Group-based Network router resolution with concrete and group-derived peers deduplicated.
- A resource `Routing available` binary sensor that follows both topology and peer updates.

### Changed

- Connected routing peer totals now include peers selected through router groups.
- Incomplete router, group, peer, or connection data produces an unavailable entity instead of a misleading partial count or false state.

### Limits

- Routing availability reflects enabled resources, enabled routers, resolved routing peers, and their Management Service connection state. It does not test ACLs, DNS, traffic, or end-to-end VPN reachability.

## [0.2.0] - 2026-09-22

### Added

- Useful peer states: IP address, accessible peers, last login, SSH, ephemeral, login expiry, approval status, and optional IPv6/hostname/DNS/OS diagnostics.
- Read-only Networks, Resources, and Routers monitoring with an independent five-minute coordinator, bounded concurrency, and partial-section availability.
- Account and network totals, dynamic resource devices, conservative cleanup, and aggregate-only topology diagnostics.
- Native dynamic Markdown dashboard with no third-party cards or fixed entity IDs.

### Changed

- Existing integration-disabled last-seen and approval entities are enabled during the version-2 migration; user-disabled entities stay disabled.
- Peer and topology entities expose the stable `netbird_key` used by the dashboard.

### Privacy

- Enabled IP, hostname, DNS, operating-system, and resource-address states can be retained by Home Assistant Recorder.
- Diagnostics continue to exclude tokens, identifiers, names, addresses, private URLs, and raw API payloads.

## [0.1.0] - 2026-09-22

### Added

- UI setup and reauthentication for one NetBird Cloud account using a personal access token.
- Read-only, 60-second coordinated polling of the account peer list.
- Account peer counts and per-peer connectivity, login expiry, approval, and last-seen entities.
- Dynamic peer discovery and conservative cleanup after 10 successful missing-peer snapshots.
- Secret-safe diagnostics, translated Repairs, and English and Ukrainian interface text.
- HACS custom-repository metadata, bilingual documentation, and a reproducible quality gate.

### Security and privacy

- Requests use Home Assistant's shared async HTTP session and a 10-second timeout.
- Logs and diagnostics exclude tokens, raw API responses, private addresses, and peer identities.

[1.3.0]: https://github.com/rodion981/ha-netbird/releases/tag/v1.3.0
[1.3.0-rc.2]: https://github.com/rodion981/ha-netbird/releases/tag/v1.3.0-rc.2
[1.3.0-rc.1]: https://github.com/rodion981/ha-netbird/releases/tag/v1.3.0-rc.1
[1.2.0-rc.1]: https://github.com/rodion981/ha-netbird/releases/tag/v1.2.0-rc.1
[1.1.0-rc.2]: https://github.com/rodion981/ha-netbird/releases/tag/v1.1.0-rc.2
[1.1.0-rc.1]: https://github.com/rodion981/ha-netbird/releases/tag/v1.1.0-rc.1
[1.0.6]: https://github.com/rodion981/ha-netbird/releases/tag/v1.0.6
[1.0.5]: https://github.com/rodion981/ha-netbird/releases/tag/v1.0.5
[0.1.0]: https://github.com/rodion981/ha-netbird/releases/tag/v0.1.0
[1.0.2]: https://github.com/rodion981/ha-netbird/releases/tag/v1.0.2
[0.2.0]: https://github.com/rodion981/ha-netbird/releases/tag/v0.2.0
[0.3.0]: https://github.com/rodion981/ha-netbird/releases/tag/v0.3.0
[1.0.0]: https://github.com/rodion981/ha-netbird/releases/tag/v1.0.0
[1.0.1]: https://github.com/rodion981/ha-netbird/releases/tag/v1.0.1
