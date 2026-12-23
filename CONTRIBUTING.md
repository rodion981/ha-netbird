# Contributing

See the [approved development roadmap](docs/superpowers/specs/2026-09-23-development-roadmap.md)
and [capability matrix](docs/superpowers/specs/2026-09-23-development-roadmap.md#capability-matrix)
for planned work. The roadmap links to the implementation plan for the next milestone.

## Development baseline

Use Python 3.14.2 or newer and the Home Assistant version pinned in
`pyproject.toml`. Install dependencies with `uv sync --frozen`. Runtime tests
must run on Linux or WSL.

Before submitting a change, run:

```shell
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run python -m pytest -q --cov=custom_components.netbird --cov-report=term-missing --cov-fail-under=95
```

CI also runs hassfest, HACS validation, and scans the workspace with Gitleaks.
These hosted checks are separate from local Home Assistant tests and must pass
before the release quality gate is complete.

Add focused tests for changed behavior. Keep fixtures minimal, anonymized, and
representative of documented or observed API responses.

## Scope and safety

Preserve the ConfigEntry lifecycle, async I/O, typed runtime data, translation,
and coordinator patterns selected by the integration specification. Do not add
entity platforms, services, API calls, or placeholders outside the active work
item.

Never commit credentials, cookies, private URLs, raw diagnostics, or production
API responses. Live tests must be opt-in and use a dedicated service-user token
from the environment. Logs, fixtures, exceptions, and diagnostics must redact
authentication data.

## Versioning

The project uses Semantic Versioning. Starting with `1.0.0`, backward-incompatible
changes require a new major version. The version in
`custom_components/netbird/manifest.json` is the integration release version.
Use the SemVer form in the manifest, tag and release documentation (for example,
`1.1.0-rc.1`) and its PEP 440 equivalent in `pyproject.toml` and `uv.lock`
(`1.1.0rc1`).
Releases and tags are created only after the matching quality gate passes.
