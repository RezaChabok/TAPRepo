# ADR-0001: Keep Django ORM and SQLite for the v2 core

Date: 2026-12-08
Status: Accepted

## Context

The existing application and persistent data are Django/SQLite. Replacing the ORM or storage engine during the integrity and workspace-scope repair would multiply migration risk. The required base workflow must be usable without an HTTP server or resident service.

## Decision

Retain Django models, migrations, and SQLite as the source of truth. Extract transactional operations into app-level services and make the local CLI an in-process caller of those services. Keep DRF/JWT routes available for authenticated server mode. Use the same SQLite ORM schema for local and API use; local initialization is explicit and refuses to adopt an unrecognized existing database.

## Alternatives considered

- Rewrite the data layer in raw `sqlite3` or a new ORM: rejected for now because it duplicates schema/migration logic and risks divergence from the established API.
- Require PostgreSQL or a resident service: rejected because it violates the offline, single-user local baseline.
- Make CLI commands call the HTTP API: rejected because local use would require a running server, credentials, and network stack.

## Consequences

- Local CLI startup still pays Django ORM startup cost for database commands; help stays stdlib-only.
- Django, DRF, JWT, and configuration dependencies are core dependencies in the current package because settings and serializers load them.
- SQLite concurrency and encryption limitations remain; document them rather than promising unsupported guarantees.
- API and CLI share services, validation, and workspace rules. Model-level writes from unrelated code paths remain a review concern.

## Evidence

`manage.py check` and migration drift checks pass in the recorded environment. The Django test runner applies migrations to an in-memory SQLite test database. A built wheel was installed without dependencies into the existing test environment and exercised against a new scratch database; see `BASELINE.md` and `IMPLEMENTATION_STATUS.md`.
