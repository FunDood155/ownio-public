> **Reference note:** Historical console upgrade instructions, not a V7 migration or bootstrap procedure. See [current operations](../docs/operations.md); do not reapply migrations.

# Managed Central v2 integration runbook

> **Historical guide:** This document predates the current Phase 07 V3 managed application. For exact V7 startup, restricted roles, migration prerequisites and local acceptance, use the Task 020 runbook (private implementation history retained). Do not execute legacy V2 operational or migration commands against V3.

**Pending separate owner authorization.** Keep the service private throughout.
Use the reviewed Task 010 revision, Python 3.12+ and pinned Central dependencies.
Keep the accepted Task 008 revision and its matching state for recovery.

1. **Rehearse.** Follow [isolated test setup](MULTI_USER_OPERATIONS.md) with
   a fresh, dedicated local PostgreSQL cluster, synthetic data and no inherited
   database settings. The test administrator needs role and database creation
   rights. The upgrade test creates and removes its own temporary sibling database.
   Never run fixtures on an existing project. From the repository root run
   `python -m pytest -q -rs -o asyncio_default_fixture_loop_scope=function tests`.
2. **Prepare downtime.** Verify the target database identity, private schema,
   migration owner, least-privilege runtime role, TLS verification, advisory locks
   and session-capable pooler. Confirm version history [1] for an existing v1
   installation. Pause admissions, drain work, verify no outstanding requests,
   stop Central cleanly and stop competing operators. Confirm leadership released.
   Keep all recovery markers. Stop on ambiguous execution or settlement.
3. **Protect data.** Back up the private schema, data, permissions, roles and
   protected Central state. Verify a restore in isolation. Compare account,
   credential, quota, server and request counts, relationships and charge totals.
   Record counts only. Do not proceed without a usable restore point.
4. **Upgrade offline.** Use the protected migration connection procedure in
   [operations](MULTI_USER_OPERATIONS.md) and run
   `python -m central.managed migrate`. Remove the migration credential from
   the process environment afterward. The transaction takes the Central lock,
   installs v1 only for a fresh database and applies v2 to v1. Repeating on
   [1,2] is safe. Startup and idle reconnect never run migrations.
5. **Verify before traffic.** Use the restricted runtime connection for
   `python -m central.managed check`. Verify [1,2], unchanged previous counts,
   charges and credential ownership, historical API attribution and null unknown
   fields. Confirm the unique unfinished-account index and source/key constraints.
   Start a single `python -m central` under the existing protected state.
   Check local /health, database authority across multiple 30-second probe
   intervals and fresh Connector inventory. Keep recovery controls intact.
6. **Smoke test when authorized.** Resume under controlled access. Verify
   approved-only login, cookie refresh and logout, public catalog, existing
   key-based model listing and chat, zero-key Playground JSON and SSE, shared
   quota and separate account histories. Reconcile usage, timings, analytics
   and CSV using [console contracts](CONSOLE_API.md). Confirm safe failure
   handling and normal idle leadership over the previous 40-minute failure window.
   Restore the intended admission policy. Keep daily cleanup on its existing schedule.

## Recovery

On failure stop traffic and Central. Determine committed migration history with
the intended database owner. If v1 remains intact after transaction rollback,
correct the cause before retrying or use the matching v1 build. An uncertain
commit requires verification before retry. A v2 database requires v2 code.
Never delete version records, force advisory locks or run Task 008 against v2.
Prefer a forward repair. A rollback to v1 requires an authorized, verified
pre-upgrade restore with matching Central state and reconciliation of subsequent
writes and revocations. Prevent reactivation of superseded credentials. If
leadership, pending work, backup integrity or data loss is uncertain, stay
offline for operator review.
