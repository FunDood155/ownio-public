# Ownio documentation

Start with the [project README](../README.md). This index separates the current
V7 implementation and recorded Ubuntu/Vercel deployment from earlier
experiments. Later verified records and accepted source take precedence over
older handoffs. Operational material is retained, not erased.

## Current guides

- [Architecture and trust boundaries](architecture.md)
- [Developer API](developer-api.md)
- [Self-hosting and operations](operations.md)
- [Project status, verification and limitations](project-status.md)
- [Public source snapshot](repository-readiness.md)
- Task 028 delivery record (private implementation history retained)

## Operational references

Read the current operations guide before following any commands in an archive.
Use only authorized environments and independently verified configuration.

| Reference | How to use it |
| --- | --- |
| 022 Ubuntu/public production deployment (private implementation history retained) | Last approved deployment topology and production runbook; operational identifiers are private. |
| 021 public-access correction (private implementation history retained) | Bridge allowlist, dedicated ingress, one-use capability and private management security. |
| 020 final V7 integration (private implementation history retained) and 020D leadership compatibility (private implementation history retained) | Schema [1–7], startup and lifecycle, restricted authority and session-pooler identity; earlier migration-pending statements are historical. |
| 023 developer (private implementation history retained), 024 contributor (private implementation history retained), 025 administration (private implementation history retained), 027 session continuity (private implementation history retained) | Accepted UI evidence and remaining operational checks. |
| [Deployment templates](../deploy/), [Central configuration](../central/), [Connector source](../connector/) | Match the actual accepted version. Never use unrendered/example values as credentials. |
| [Frontend guide](../frontend/README.md) | Development/build/test reference; use the current operations guide for cloud/public modes and deployment. |

## Historical reference, retained for continuity

- Task archive (private implementation history retained) and original handoffs (private implementation history retained): phase-specific
  decisions, evidence, corrections and rollback context. The full historical material is retained privately, outside this distribution.
- 021 initial cloud deployment (private implementation history retained),
  022 Windows/Vercel (private implementation history retained), and
  [deployment preparation README](../deploy/README.md): superseded topology
  experiments, not current production instructions.
- [Central README](../central/README.md), [fleet operations](../central/FLEET_OPERATIONS.md),
  [multi-user operations](../central/MULTI_USER_OPERATIONS.md),
  [console API](../central/CONSOLE_API.md), [console upgrade](../central/CONSOLE_UPGRADE.md):
  retain earlier managed/fleet contracts and recovery context; V7 migrations,
  identity CLI, route definitions and restricted roles supersede obsolete
  V2 procedures. Do not bootstrap or start a competing instance.
- [Standalone gateway](../gateway/README.md), [gateway operations](../gateway/OPERATIONS.md)
  and [terminal playground](../playgrounds/terminal/README.md): earlier
  standalone workflows kept available; not the live public architecture.
