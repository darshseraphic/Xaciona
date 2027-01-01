# PG-10 production go/no-go review

**Status** **NOT AUTHORIZED**. This is a review worksheet. Completing it does
not authorize a cutover. Store the completed record in protected owner-controlled
storage, alongside the independently authenticated authorization and receipts.

## Preflight

Record the change reference, authorized operator, owner, maintenance window,
source identity, target identity, snapshot and migration-plan hashes in the
protected record. Link accepted PG-9.4, PG-9.5, PG-9.6 and representative
reconciliation evidence. Verify TLS, restricted roles, migration ledger,
constraints, sequences, matching file/key recovery, and backup restore evidence.
Confirm rollback authority, monitoring and the approved recovery objectives.
Any missing or mismatched evidence means no-go.

## Execution review

1. Arrange the approved maintenance window and block incoming and background writes.
2. Verify all writers are quiesced. Preserve the final SQLite snapshot and paired files and keys.
3. Verify the destination identity and apply the separately approved migration plan.
4. Reconcile rows, payloads, references, audit continuity, TOTP and sequence state.
5. Record the potential PostgreSQL write boundary before startup. Obtain the
   separate configuration approval, then verify health and critical workflows.
6. Keep maintenance active until the authorized owner reviews the results.
   Monitor after release and retain the original recovery set.

The [cutover and rollback guide](../PG10-CUTOVER-AND-ROLLBACK.md) contains the
required checks and command reference. Run `python -m scripts.database.pg10_cutover plan`
for the ordered checks. Use `authorization-check` with the protected inputs
documented in the guide. The validator never executes a cutover.

## Decision record

Record the evidence references, reviewer identity, decision, timestamp and
scope through the approved owner process. Record the first possible write time
and final health checks separately. The default decision is **NO-GO**.

If writes are possible or uncertain, quiesce and preserve both databases and
paired state. Require reconciliation and a separately approved recovery plan.
Configuration reversal alone can lose PostgreSQL writes. The offline command
`python -m scripts.database.pg10_cutover rollback --traffic-state unknown`
returns the conservative decision.
