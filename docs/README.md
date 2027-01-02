# XACIONA documentation

Start with the [project README](../README.md) for the product overview and quick
start. The [administrator guide](GUIDE.md) covers first launch and daily use.

## Getting started and deployment

- [Native Windows deployment](WINDOWS-NATIVE-POSTGRESQL.md)
- [Docker Compose and external PostgreSQL](DOCKER-DEPLOYMENT.md)
- [Administrator guide](GUIDE.md)
- [Development setup](../README.md#development-and-documentation)

## Architecture and security

- [Application and database architecture](../README.md#architecture-and-security-basics)
- [Security policy and request protections](../SECURITY.md)
- [WebSocket resource protection](WEBSOCKET-SECURITY.md)
- [Configuration reference](../README.md#configuration)

## PostgreSQL migration

- [Final completion review and outstanding decisions](FINAL-COMPLETION-REVIEW.md)
- [Migration roadmap and current gate status](POSTGRESQL-MIGRATION-ROADMAP.md)
- [PG-8 connection pooling and optimization](PG-8-POSTGRESQL-OPTIMIZATION.md)
- [PG-9 operational readiness](PG-9-ARCHITECTURE.md)
- [PG-9.4 operational acceptance register](PG-9.4-OPERATIONS-AND-ACCEPTANCE.md)
- [PG-9.4 operational readiness](PG-9.4-OPERATIONAL-READINESS.md)
- [PG-9.4 Windows host checklist](PG-9.4-HOST-EXECUTION-CHECKLIST.md)
- [PG-10 cutover and rollback controls](PG10-CUTOVER-AND-ROLLBACK.md)
- [PG-10 representative rehearsal procedure](PG10-REPRESENTATIVE-DATA-REHEARSAL.md)
- [SQLite-to-PostgreSQL migration](SQLITE-TO-POSTGRESQL.md)
- [PG-12 SQLite retirement inventory](SQLITE-RETIREMENT-INVENTORY.md)

## Operations

- [PG-11 backup and recovery](PG11-BACKUP-OPERATIONS.md)
- [PG-9.3 recovery acceptance](PG-9.3-DISASTER-RECOVERY.md)
- [PG-9.4 alert and incident runbooks](PG-9.4-ALERT-AND-INCIDENT-RUNBOOKS.md)
- [PG-9.4 credential operations](PG-9.4-CREDENTIAL-OPERATIONS.md)
- [Troubleshooting and CI triage](GITHUB-ACTIONS-FAILURE-TRIAGE.md)

## Development

- [Contributing](../CONTRIBUTING.md)
- [CI workflow](../.github/workflows/ci.yml)
- [Developer handoff](development/AI-HANDOFF.md)
- [Database tooling](../scripts/database/README.md)
- [Diagnostics tooling](../tools/diagnostics/README.md)

## Historical records

- [Former README migration and CI notes](README-HISTORICAL-MIGRATION-NOTES.md)

Historical reports retain their original results and time-specific decisions.
Use the [roadmap](POSTGRESQL-MIGRATION-ROADMAP.md) for the current status.
The records below do not authorize production changes.

- [PG-9.2/9.3 implementation notes](PG-9.2-3-IMPLEMENTATION-NOTES.md),
  [PG-9.3 acceptance record](PG-9.3-ACCEPTANCE.md)
- [PG-9.4 implementation notes](PG-9.4-IMPLEMENTATION-NOTES.md),
  [roadmap addendum](PG-9.4-ROADMAP-ADDENDUM.md),
  [drill plan](PG-9.4-DRILL-PLAN.md),
  [credential, TLS and retention](PG-9.4-CREDENTIAL-TLS-RETENTION.md)
- [PG-9.4 implementation report](PG94-IMPLEMENTATION-REPORT.md),
  [readiness audit](PG94-READINESS-AUDIT-20261229.md),
  [host review](PG94-WORK-PACKAGE-8-HOST-REVIEW.md),
  [bulk findings](PG94-BULK-RUN-FINDINGS.md)
- [PG-9.4 regression](PG94-WORK-PACKAGE-2-REGRESSION.md),
  [work package 3](PG94-WORK-PACKAGE-3.md),
  [OA-1 runbook](PG94-OA1-RUNBOOK.md),
  [OA-1 follow-up](PG94-OA1-FOLLOWUP-RUNBOOK.md),
  [operational acceptance runbook](PG94-OPERATIONAL-ACCEPTANCE-RUNBOOK.md)
- [DR-08 initial correction](PG94-DR08-SOCKETPAIR-FIX.md),
  [loopback correction](PG94-DR08-ROOT-CAUSE-FIX.md),
  [WinSock correction](PG94-DR08-WINSOCK-FIX.md)
- [PG-10 implementation report](PG10-IMPLEMENTATION-REPORT.md),
  [engine inventory](PG10-MIGRATION-ENGINE-AUDIT.md),
  [disposable rehearsal](PG10-MIGRATION-REHEARSAL.md),
  [data reconciliation](PG10-DATA-RECONCILIATION.md),
  [schema integrity](PG10-SCHEMA-INTEGRITY-REPORT.md)
- [PG-10 representative reconciliation](PG10-REPRESENTATIVE-DATA-RECONCILIATION.md),
  [application recovery](PG10-APPLICATION-RECOVERY-REPORT.md),
  work packages [5](PG10-WORK-PACKAGE-5-REPORT.md),
  [6](PG10-WORK-PACKAGE-6-REPORT.md) and [7](PG10-WORK-PACKAGE-7-REPORT.md)
- [PG-7 cryptographic continuity](PG7-CRYPTOGRAPHIC-CONTINUITY.md),
  [security rehearsal](PG7-SECURITY-MIGRATION-REHEARSAL.md),
  [security reconciliation](PG7-SECURITY-RECONCILIATION.md)
- [Database operations addendum](../scripts/database/README-PG94-ADDENDUM.md),
  [changelog](../CHANGELOG.md), [license](../LICENSE.md)

The [bundled QR generator notice](../src/vendor/qrcode/README.md) belongs to
the vendored component and is maintained with that component.
