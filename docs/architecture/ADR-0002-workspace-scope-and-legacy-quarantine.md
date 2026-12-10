# ADR-0002: Workspace-scoped records and quarantine for ambiguous legacy data

Date: 2026-12-08
Status: Accepted

## Context

Targets and parameters were previously global. Scoping them to a requesting user without preserving shared records could disclose data or silently assign ownership. Legacy rows may not identify an owner, and old many-to-many relations may be ambiguous.

## Decision

Add `Workspace` and `WorkspaceMembership`. Scope Target, Target Site, Parameter, Parameter Site, and Knowledge documents to a workspace; enforce workspace+address/name identities where specified. API reads are filtered to the resolved membership; writes require editor/admin role. Local CLI operations require an explicit workspace when multiple non-quarantined workspaces exist. Legacy rows without safe ownership are placed in `Legacy records — review required`, marked quarantined, with no membership automatically granted. Shared legacy findings/sites are migrated without fabricating site/category pairings.

## Alternatives considered

- Assign every legacy row to the first user or a new personal workspace: rejected because it invents ownership and may disclose data.
- Leave old rows globally visible: rejected because it defeats isolation.
- Drop rows that cannot be assigned: rejected because it loses user data.

## Consequences

- Quarantined records are retained but are not available through normal user workspace resolution or local workspace selection.
- The `taprepo-reconcile` utility inventories and compares recognized legacy schemas on isolated copies; unsupported schemas remain uncertain and require manual review. It never migrates or promotes a database.
- Two records may share a display address across workspaces without becoming the same scoped record. Cross-workspace related-object IDs must never be accepted as proof of authorization.
- SQLite alone cannot enforce that every many-to-many association has the same workspace as its parent; application services and scoped queries enforce this and regression tests must keep guarding it.

## Evidence

API tests verify two-user isolation, explicit workspace selection, viewer write denial, and scoped duplicate-address handling. Migration tests verify finding occurrence preservation and splitting a shared Parameter Site by workspace. No migration was run on the original database.
