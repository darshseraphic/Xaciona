# PG-9.4 – BLOCKED: Validator audit

The offline checks below validate supplied evidence. They cannot authenticate an
operator or establish that a live drill occurred. Keep approvals and evidence
under independent owner control outside Git. No gate is accepted by this audit.

| Rule | Implementation | Synthetic test | Result |
|---|---|---|---|
| Missing or incomplete OA-2 through OA-5 reports block sign-off | `run_oa6`, `_validate_stage_report` | `test_oa6_never_accepts_without_all_stage_reports_and_signoff` | Enforced |
| Evidence age and timezone must be valid | `evidence_time_valid`, `run_oa6` | `test_oa6_passes_only_with_all_stage_evidence_and_explicit_operator_signoff` and stage validation | Enforced |
| Changed upstream reports invalidate OA-5 and reviewed digest | `run_oa6`, `review_digest` | `test_oa6_passes_only_with_all_stage_evidence_and_explicit_operator_signoff`, `test_oa6_changed_evidence_index_invalidates_review` | Enforced |
| All eight drills must pass and attest non-destructive execution | `_validate_stage_report`, `evaluate_drills` | `test_consolidated_phase_requires_each_non_destructive_drill`, OA-6 synthetic test | Enforced |
| Facilitator, completion time and evidence reference required | `_drill_attested`, `evaluate_drills` | OA-6 synthetic test and offline operations tests | Enforced |
| Final approval needs identity, explicit decision, aware timestamp and reviewed digest | `run_oa6`, `_checks` | `test_oa6_requires_timezone_aware_final_approval`, OA-6 synthetic test | Enforced |
| Target and cluster identity must match | `run_oa6`, `assess` | `test_oa6_rejects_mixed_database_evidence`, `test_rejects_untrusted_or_incomplete_evidence` | Enforced |
| Actual alert delivery, identities, policy and host drills | Owner-controlled staging evidence | No live checks authorized here | BLOCKED |

## Operator evidence handoff

OA-5 probes cannot attest that an operator facilitated a drill. The authorized
operator supplies a protected JSON file through `PG94_DRILL_ATTESTATIONS_FILE`.
It contains the exact `target`, `input_sha256` from the OA-5 report, and a
`drills` object keyed by `DR-01` through `DR-08`. Each entry requires
`non_destructive=true`, `facilitator`, timezone-aware `completed_at_utc` and
`evidence_ref`. Run OA-5 again after recording those attestations. A changed
upstream report invalidates the binding. This file is an attestation, not proof
of identity or a substitute for reviewing the underlying records.

The final authorized operator supplies `--approved-at-utc` with the recorded
approval timestamp alongside the reviewed digest. Approval must follow the
upstream reports. Without these inputs OA-6 remains incomplete.
