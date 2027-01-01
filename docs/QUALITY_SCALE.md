# NetBird integration quality evidence

<!-- netbird-doc-contract: {"release":"1.4.0-rc.1","endpoints":["/api/accounts","/api/peers","/api/networks","/api/networks/{id}/resources","/api/networks/{id}/routers","/api/peers/{id}/accessible-peers","/api/instance/version","/api/events/audit","/api/reverse-proxies/clusters","/api/reverse-proxies/domains"],"group_router_resolution":"supported","evidence":["mocked-tests","hosted-ci","manual-live"],"distribution":["hacs-default","hacs-custom","manual"],"branding":"included"} -->

This checklist records evidence for the `1.4.0-rc.1` candidate on NetBird Cloud and self-hosted deployments. Results explicitly tied to older releases are historical. The protected self-hosted lifecycle check passed for an older release, with coverage of non-empty self-hosted peers still pending. The evidence below includes repository tests, named hosted runs, and bounded live checks. Home Assistant Core quality tiers follow the [Home Assistant rules](https://developers.home-assistant.io/docs/core/integration-quality-scale/rules/).

## Reproducible gate

On Linux or WSL with Python 3.14.2 or newer:

```shell
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run python -m pytest -q --cov=custom_components.netbird --cov-report=term-missing --cov-fail-under=95
```

On native Windows, run the first three `uv run` checks. Home Assistant runtime tests need Linux/WSL because its import path requires POSIX `fcntl`. CI also runs hassfest, HACS validation, and Gitleaks. A local pass does not establish those hosted results or a live API pass. Use opt-in, environment-provided disposable credentials for any later live check; never commit the response, diagnostics, token, identifiers, names, addresses, or private URLs.

Release `1.0.6` adds regression tests for partial responses, duplicate topology IDs, ambiguous device ownership, missing connectivity data, multiple accounts, rate limits, DNS timeouts and snapshot indexes. The full mocked suite targets HA 2026.9.3. A separate HA 2026.12.2 smoke test covered both coordinators, simulated connection loss and recovery. No live deployment or HACS upgrade was tested for this release.

Release `1.0.5` covers connected and disconnected group routers with an empty peer ID, Go zero timestamps and UTC conversion overflow for optional peer dates. The API comparison uses the NetBird v0.85.1 source and OpenAPI specification. It does not establish live Cloud or self-hosted behavior.

Release `1.0.4` fixes the integration documentation URL and updates bilingual installation guidance after HACS default-catalog acceptance. Repository tests check the documentation URL and consistent distribution metadata. Monitoring behavior is unchanged from `1.0.3`.

Release `1.0.3` added tests for private-error suppression in debug logs, draining failed/cancelled request batches, numeric and HTTP-date retry hints, nested rate limits, non-ASCII CA and DNS form errors, multi-account dashboards, and custom device names. Release `1.0.6` retains these and the v1.0.2 lifecycle and guarded-transport regression coverage. These are synthetic/mocked runtime checks. The historical live run below does not validate the v1.0.2 transport changes or these failure paths; a fresh real self-hosted deployment remains outside this patch evidence. Current-release HACS upgrade and frontend results are recorded separately in the release notes when performed; mocked tests do not establish them.

Evidence classes remain separate:

- Local static evidence: Ruff and mypy run in the developer environment.
- Local runtime evidence: pytest runs in Linux/WSL against anonymized fixtures and mocked responses.
- Hosted evidence: publication requires quality, hassfest, HACS validation, and Gitleaks on the release commit.
- Release evidence: [v1.0.6](https://github.com/rodion981/ha-netbird/releases/tag/v1.0.6), its tag workflow, the official NetBird brand asset, and the direct HACS repository button form the release evidence.
- HACS default-catalog evidence: [hacs/default PR #11339](https://github.com/hacs/default/pull/11339) was approved and merged on 20 October 2026. This confirms catalog inclusion; installation and frontend behavior remain separate evidence.
- Live API evidence: the protected [manual live API contract run](https://github.com/rodion981/ha-netbird/actions/runs/36159603786/job/108170984157) passed on 25 September 2026 for the account, peer, network, resource, router, and peer-group input shapes used by v0.3.0. This is point-in-time shape evidence only; it does not verify derived entities or reachability.
- Self-hosted live evidence: on 27 September 2026, a disposable NetBird `0.79.0` combined server behind an Nginx HTTPS reverse proxy passed private-CA setup, config-entry load, peer and topology polling, reload, same-account PAT reauth, same-account endpoint/dashboard reconfigure, untrusted-CA failure, and fail-closed HTTPS redirect handling. The account contained one Network, one Resource, and one group-based Router. The peer endpoint succeeded with an empty list; a non-empty peer on this self-hosted deployment was not separately exercised. Public DNS, Let's Encrypt, frontend rendering, installation through HACS, and end-to-end VPN reachability were not tested. The disposable PAT, CA, URL, identifiers, response bodies, containers, volume, and test harness were removed after the run.
- Frontend and installation evidence must be recorded separately from automated test results when performed.

## Implemented rule evidence

Audit Events adds opt-in `GET /api/events/audit` every 15 minutes with one background startup check. A private HA Store checkpoint tracks only bounded per-entry IDs and timestamps with delivery status. The event platform publishes a bounded batch of allowlisted event types and keeps the source timestamp distinct from the HA event timestamp. The audit-specific gap sensor reports uncertainty separately from peer and topology health. See [runtime tests](../tests/test_audit.py) and [API tests](../tests/test_audit_api.py). Audit input shapes come from NetBird `v0.85.2` and mocked tests. Live endpoint access and delivery remain to be verified.

Reverse Proxy monitoring adds opt-in `GET /api/reverse-proxies/clusters` every five minutes and `GET /api/reverse-proxies/domains` every six hours, with one background startup check per list. The two coordinators share the existing client, concurrency limit, and PAT cooldown. Access failures are isolated per endpoint and retried after at least six hours or on reload. The five account-level sensors use aggregate counts. The domain list is filtered to `type=custom`, and an omitted cluster `online` field leaves that count unknown. The [API tests](../tests/test_reverse_proxy_api.py) use synthetic data, and the [runtime tests](../tests/test_reverse_proxy.py) verify request counts and isolation with mocked transport.

- **Cloud live evidence, 1 January 2027:** Both list requests returned `200` with JSON arrays of objects. The integration parsed one cluster and one built-in domain. The account returned zero custom domain rows. The trace recorded exactly one GET per list.
- **Self-hosted live evidence, 1 January 2027:** A disposable NetBird Management and reverse proxy `0.86.1` ran in an isolated WSL network namespace. With a test PAT over loopback HTTP, both lists returned `200` and JSON arrays of objects. Clusters contained one `account` row with `online` (boolean) and `connected_proxies` (integer). Domains contained one `free` row and one `custom` row with string `id` and `target_cluster` and boolean `validated=false`. The integration counted one visible and online cluster, one connected proxy, and one unverified custom domain. The trace recorded one GET per Management list. Bootstrap used three POSTs and one separate GET to the proxy startup endpoint. The temporary processes were stopped and their data was removed. This run covers the list contract and parsing over loopback. The earlier private-CA test above covers HTTPS setup independently.

Advanced Monitoring in `1.2.0-rc.1` adds opt-in `GET /api/peers/{id}/accessible-peers` and `GET /api/instance/version` using the existing HTTPS client. Each selected map adds one request per 15 minutes, up to five maps and two concurrent map requests per entry. The existing `GET /api/accounts` is shared by account settings, SSO deadline estimates and pinned client comparison at one request per six hours. Setup reuses the existing account response. Self-hosted Management version monitoring adds one request per 12 hours. Maps and version each run an initial background check. The defaults preserve the core budget. See [monitoring runtime tests](../tests/test_monitoring.py) and [options tests](../tests/test_options.py). The optional endpoint shapes were checked against NetBird `v0.85.2` source and exercised with mocked data. Live availability and access can vary by deployment and credentials.

Peer Security & Network Health in `1.1.0-rc.2` uses only the five existing
GET endpoints. The request budget regression exercises setup, reload and an aligned
five-minute window with 0, 1 and 5 networks. Peer health totals require complete
reported values. The setup settings snapshot uses a validated allowlist and has
no independent poll. Redundancy and policy warnings consume cached peer and topology
data. Inconsistent topology sections suspend dependent warnings and resource cleanup.
Any missing peer requires a local confirmation bound to the loaded entry and
current peer inventory, followed by ten successful polls. Changes or failed
refreshes revoke consent. Self-hosted validation also checks section inventories. Direct router conflicts and incomplete router data for
known networks also suspend peer cleanup. A disposable HA 2026.9.3 rehearsal
with mocked NetBird responses compared 24 existing registry entries and rendered
both dashboard templates before and after upgrading and restoring the backup.
Rolling back the code alone left nine inactive new registry entries. Restoring
the pre-upgrade backup removed those residual entries.
See [API tests](../tests/test_api.py), [polling regression](../tests/test_polling_regressions.py),
[peer lifecycle tests](../tests/test_entities.py), and
[topology entity tests](../tests/test_topology_entities.py).

| Rule or behavior | Evidence |
| --- | --- |
| UI config flow, test before configure, unique config entry, and reconfiguration | [config_flow.py](../custom_components/netbird/config_flow.py), [test_config_flow.py](../tests/test_config_flow.py) |
| Test before setup and typed runtime data | [__init__.py](../custom_components/netbird/__init__.py), [test_coordinator.py](../tests/test_coordinator.py) |
| Appropriate shared polling and refresh failures | [const.py](../custom_components/netbird/const.py), [coordinator.py](../custom_components/netbird/coordinator.py), [test_coordinator.py](../tests/test_coordinator.py) |
| Separate five-minute topology polling, `1 + 2N` request budgeting, concurrency 6, and partial-section isolation | [topology.py](../custom_components/netbird/topology.py), [test_topology.py](../tests/test_topology.py) |
| Stable entity IDs, names, classes, categories, and disabled diagnostic entities | [entity.py](../custom_components/netbird/entity.py), [sensor.py](../custom_components/netbird/sensor.py), [binary_sensor.py](../custom_components/netbird/binary_sensor.py), [test_entities.py](../tests/test_entities.py) |
| Dynamic devices, unload listener cleanup, stale removal, and blocked-cleanup Repair | [lifecycle.py](../custom_components/netbird/lifecycle.py), [test_entities.py](../tests/test_entities.py) |
| Network and resource devices, group-aware routing summaries, routing availability, dynamic discovery, and conservative topology cleanup | [routing.py](../custom_components/netbird/routing.py), [topology_entity.py](../custom_components/netbird/topology_entity.py), [topology_lifecycle.py](../custom_components/netbird/topology_lifecycle.py), [test_routing.py](../tests/test_routing.py), [test_topology_entities.py](../tests/test_topology_entities.py) |
| Translated config, entities, errors, and Repair guidance | [strings.json](../custom_components/netbird/strings.json), [uk.json](../custom_components/netbird/translations/uk.json), [test_repository_quality.py](../tests/test_repository_quality.py) |
| Allowlisted diagnostics | [diagnostics.py](../custom_components/netbird/diagnostics.py), [test_diagnostics.py](../tests/test_diagnostics.py) |
| Documentation for setup, removal, updates, entities, uses, and limitations | [English README](../README.md), [Ukrainian README](../README.uk.md) |
| Runtime end-to-end behavior within Home Assistant tests | [test_mvp_integration.py](../tests/test_mvp_integration.py) |
| Async API with injected sessions: shared HA Cloud session and owned self-hosted guarded resolver | [api.py](../custom_components/netbird/api.py), [__init__.py](../custom_components/netbird/__init__.py), [test_api.py](../tests/test_api.py) |
| Explicit Cloud/self-hosted profiles, HTTPS-origin normalization, private CA verification, fail-closed redirects, and identity-preserving v2-to-v3 migration | [deployment.py](../custom_components/netbird/deployment.py), [config_flow.py](../custom_components/netbird/config_flow.py), [test_deployment.py](../tests/test_deployment.py), [test_config_flow.py](../tests/test_config_flow.py) |
| Native dynamic dashboard without third-party cards or generated entity IDs | [dashboard example](../examples/netbird-dashboard.yaml), [test_dashboard_example.py](../tests/test_dashboard_example.py) |

The audit event entity uses Home Assistant's standard event automation support. The integration has no custom actions, custom conditions, local discovery or push subscriptions. The manifest uses `local_polling` for direct polling of a user-managed server and also supports Cloud. Branding and HACS metadata are included. Publication requires hassfest, HACS validation, Gitleaks and the quality gate on the release commit. The integration is listed in the HACS default catalog, with custom-repository and manual installation also available. Coverage is measured with the command above.

## API assumptions and limits

- Cloud uses the fixed `https://api.netbird.io` origin. Self-hosted setup accepts only a normalized HTTPS origin with no credentials, path, query, or fragment. It rejects loopback, unspecified, link-local, multicast, and hostnames resolving to those classes while allowing private LAN addresses. The integration uses `GET /api/accounts`, `GET /api/peers`, `GET /api/networks`, `GET /api/networks/{id}/resources`, and `GET /api/networks/{id}/routers`. [NetBird API reference](https://docs.netbird.io/api), [deployment policy](../custom_components/netbird/deployment.py), [client](../custom_components/netbird/api.py).
- API and dashboard origins are separate. The dashboard origin is optional and never receives the PAT. Every API request verifies TLS, refuses redirects, and uses either the normal trust store or an explicit PEM CA bundle. There is no disabled-verification path, HTTP fallback, mTLS, endpoint discovery, or subpath hosting.
- Self-hosted compatibility is capability-based. Initial setup and endpoint reconfigure require the complete consumed account, peer, network, resource, and router schemas. No undocumented minimum server version is claimed.
- The account list has exactly one item for a usable PAT. Peer IDs are required and unique. Optional peer fields may be absent or null. These are **integration parsing requirements**, not guarantees for every NetBird deployment.
- Invalid optional timestamps become unknown. Malformed required data fails the complete refresh. [Parser](../custom_components/netbird/api.py), [API tests](../tests/test_api.py).
- The peer coordinator polls every 60 seconds. The separate topology coordinator polls every 300 seconds. After the network list, Resources and Routers use a shared concurrency limit of six; one complete refresh costs `1 + 2N` requests for `N` networks. A failed nested section affects only that network section, and a failed topology refresh does not affect peer states.
- Connected routing peers resolves concrete and group-based routers from the bulk peer response and deduplicates peers. Missing router, group, peer, or connection data makes the result unavailable instead of presenting a partial count.
- Routing available is true when an enabled resource has at least one resolved connected routing peer. It is false for a disabled resource, no enabled routers, or a complete set of explicitly disconnected peers. Incomplete data is unavailable unless another complete path already proves true. This is not a reachability claim.
- NetBird's documented peer `connected` value represents Management Service state. End-to-end VPN access must be checked separately. HTTP 429 delta-seconds and HTTP dates set a shared cooldown for the API origin and PAT. Setup retries, manual refreshes and scheduled polls all check it before sending a request. Nested rate limits fail the topology refresh without advancing cleanup counters. The integration does not claim pagination, push delivery, automatic same-request retries, or undocumented fields.
- NetBird [describes its API error handling as beta](https://docs.netbird.io/api/guides/errors). An HTTP 404 alone does not establish PAT expiry. Cloud API surfaces may evolve. Anonymized fixtures and mocked responses verify code behavior; the protected [manual live run](https://github.com/rodion981/ha-netbird/actions/runs/36159603786/job/108170984157) separately established point-in-time input-shape evidence for the v0.3.0 endpoint set. Record future live findings separately with date, API documentation version or URL, anonymized shape, tested scope, and outcome. Never record raw production responses or identifiers.
- Deprecated legacy Routes, MSP/multi-tenant setup, OAuth, write operations, traffic telemetry, and end-to-end VPN path tests remain outside scope.
