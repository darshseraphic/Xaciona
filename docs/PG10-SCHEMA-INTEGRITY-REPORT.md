# PG-10 schema integrity

The WP-5 live PostgreSQL 18 run compared the migrated catalog with an independently initialized database built from the approved schema and migrations through 0004. It compared 301 constraints, including 53 foreign keys, and 73 index definitions. No differences were found. Constraint definitions include referenced columns and update/delete actions. Deferrability, initial deferral and validation state were compared separately.

The eight SQLite foreign-key relationships on PG-7 entities and security settings matched PostgreSQL relationship columns and actions. The restored disposable database accounted for all 12 generated identifier sequences. Ownership, association and the actual next generated value were checked against imported maximum IDs.

The sequence probe advances sequences only in the restored disposable database. No production insertion was performed. Machine-readable results are in `schema-integrity.json`, `foreign-key-parity.json` and `sequence-integrity.json` under the ignored WP-5 evidence directory.
