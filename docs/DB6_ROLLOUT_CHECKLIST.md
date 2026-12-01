# DB-6 rollout readiness checklist

**Scope:** controlled rollout of the OLTP migrations, including DB-6A through DB-6D and review moderation/escalation history. The DWH SCD2 migration is separate.

**Status:** preparation only. This checklist is not evidence that a production database is configured, backed up, migrated, or approved.

## 0. Environments and migration inventory

Keep the environments separate:

- **CI:** disposable SQL Server service and databases whose names end in `_Test`; the workflow creates them for every run. CI credentials are generated for that run and are not production credentials.
- **Local development:** use an isolated Compose project/database and a verified backup before testing upgrades. `01_init_schema.sql` is destructive and is only for a new disposable OLTP database.
- **Staging:** use a staging-only SQL Server/database, staging credentials, and a production-like restore. Complete the same ordered migration and verification steps before approving production.
- **Production:** use only the approved target and a separate migration/operator identity after change approval and a verified restorable backup. Never use CI or local credentials.

The migration inventory and dependency order are:

| Order | Script | Scope and dependency |
| --- | --- | --- |
| Fresh OLTP only | `database_scripts/01_init_schema.sql` | Creates the core OLTP tables and includes `USERS`, `PRODUCTS`, `TRANSACTIONS`, and `REVIEWS`. Destructive; never use for an upgrade. |
| Fresh OLTP only | `database_scripts/02_seed_reference_data.sql` | Seeds reference categories after the core schema. |
| 1 | `database_scripts/migrations/20261110_purchase_requests.sql` | Extends transactions and statuses; requires core OLTP tables. |
| 2 | `database_scripts/migrations/20261110_reviews.sql` | Ensures review schema/indexes; requires transactions, users, and products from core schema. |
| 3 | `database_scripts/migrations/20261111_student_id_length.sql` | Validates and standardizes `USERS.student_id`; requires `USERS`. Stop if existing IDs do not satisfy the migration. |
| 4 | `database_scripts/migrations/20261112_transaction_events.sql` | Adds transaction event history; requires `TRANSACTIONS` and `USERS`. |
| 5 | `database_scripts/migrations/20261113_user_favorites.sql` (DB-6A) | Requires `USERS` and `PRODUCTS`. |
| 6 | `database_scripts/migrations/20261113_product_reports.sql` (DB-6B) | Requires `USERS` and `PRODUCTS`. |
| 7 | `database_scripts/migrations/20261113_db6c_moderation.sql` (DB-6C) | Requires DB-6B `PRODUCT_REPORTS`, plus users/products. |
| 8 | `database_scripts/migrations/20261113_db6d_role_assignment_events.sql` (DB-6D) | Requires DB-6C `ROLES` and `USER_ROLE_ASSIGNMENTS`. |
| 9 | `database_scripts/migrations/20261120_review_moderation.sql` | Requires `USERS` and `REVIEWS`; creates review report, visibility, and action history objects. One-shot: aborts if its tables or trigger names already exist. |
| 10 | `database_scripts/migrations/20261121_review_escalation_history.sql` | Requires review moderation's `REVIEW_REPORTS`; one-shot, creates escalation history, backfills unresolved legacy escalations, then clears escalation-as-final-resolution metadata. |
| 11 | `database_scripts/migrations/20261202_phase3_moderation_release_media.sql` | Adds append-only review release history and product media lifecycle tables. Idempotent table guards are used; verify both objects and triggers before application deployment. |
| SQLite-only | `database_scripts/migrations/20261121_review_escalation_history.sqlite.sql` | SQLite counterpart; do not run against SQL Server. |
| Separate DWH | `database_scripts/migrations/20261111_dwh_product_scd2.sql` | Run once against an existing legacy `ChoTroUIT_DWH.dbo.dim_product` after it has been initialized and backed up. It is not an OLTP migration. A fresh DWH created with the current ETL schema does not need this upgrade. |

This order follows actual table dependencies. The review moderation and escalation migrations are deliberately not idempotent; do not retry them after a partial/uncertain run until the DBA has inspected the database and chosen a recovery path.

For an **existing database**, do not blindly replay this list. There is no universal migration ledger in the repository: confirm the database's starting schema and every completed migration from operator records and SQL Server metadata. Apply only the remaining scripts, in dependency order, after confirming prerequisites and reviewing each script's behavior. Treat missing operator records or ambiguous partial execution as a stop condition; object existence alone is not proof that a migration completed correctly.

## 1. Preconditions — stop unless all are true

- [ ] Identify the exact SQL Server instance and OLTP database from the approved deployment record.
- [ ] Confirm the deployed backend artifact contains the DB-6A through DB-6D code and migrations from an approved main commit.
- [ ] Confirm the existing database has the expected base schema and prerequisite tables `dbo.USERS`, `dbo.PRODUCTS`, `dbo.TRANSACTIONS`, and `dbo.REVIEWS`; verify each migration's additional dependencies before applying it.
- [ ] Confirm the current migration state. Do not assume a migration is absent just because a table is not visible in an application screen.
- [ ] Assign an operator/DBA, application owner, change ticket, maintenance window, and recovery owner.
- [ ] Take a full backup of the target OLTP database and verify that it can be restored to an isolated SQL Server instance. Record the backup identifier and restore-test result.
- [ ] Decide how application writes will be paused or coordinated during the schema change and how writes after the backup will be protected during recovery.

**Hard stop:** no verified restore, unknown target database, uncertain migration state, or no approved change ticket means no migration.

## 2. Identify the actual backend SQL principal

The repository reads `DATABASE_URL` from the backend runtime environment. Do not infer the identity from a CI `sa` account, local Docker Compose, a developer workstation, or `.env.example`.

A read-only diagnostic is provided at `backend/diagnose_sql_principal.py`. Run it inside the exact backend image/container with the same `DATABASE_URL` environment as the deployed API. Set the approved database name explicitly:

~~~powershell
docker exec -e EXPECTED_OLTP_DATABASE="<approved_database_name>" <backend_container_name> python diagnose_sql_principal.py
~~~

For a local backend process, run it from the `backend` directory with the same environment configuration:

~~~powershell
$env:EXPECTED_OLTP_DATABASE = "<approved_database_name>"
python diagnose_sql_principal.py
Remove-Item Env:EXPECTED_OLTP_DATABASE
~~~

The diagnostic prints the server, original/effective login, database user, database name, and membership in `sysadmin` / `db_owner`. It does not print the connection string or password. It exits with code 2 when the expected database is missing/mismatched or the runtime principal is `sysadmin` / `db_owner`.

- [ ] Match the output to the approved server/database record.
- [ ] Confirm the returned server login maps to the expected database user.
- [ ] Confirm the runtime principal is neither `sysadmin` nor `db_owner`.
- [ ] Record the identity and diagnostic result in the change ticket, but never record credentials.
- [ ] Have the DBA separate schema-migration authority from the backend runtime principal.

If the diagnostic reports `sa`, `sysadmin`, or `db_owner`, stop. Do not attempt to make an elevated principal safe by granting/denying permissions on only one table.

## 3. Prepare the audit-table permission boundary

After the actual runtime principal is positively identified and approved:

- [ ] Grant the runtime database user only `SELECT` and `INSERT` on `dbo.USER_ROLE_ASSIGNMENT_EVENTS`.
- [ ] Deny `UPDATE` and `DELETE` on that table to the runtime database user.
- [ ] Verify the runtime user cannot bypass those restrictions through `sysadmin`, `db_owner`, object ownership, or another privileged role.
- [ ] Keep `CREATE` / `ALTER` / `DROP` permissions with a separate migration/operator principal.
- [ ] Test the positive and negative permissions using the same runtime identity on a non-production clone before production change.

Do not generate or apply a `GRANT` / `DENY` statement until the real server login and database user have been confirmed. Do not use a guessed principal name.

## 4. Apply additive migrations in dependency order

For an existing OLTP database, first establish whether the core schema and each older migration are already present and complete. For a fresh disposable OLTP database only, create a new database, run `01_init_schema.sql`, then `02_seed_reference_data.sql`. The complete remaining OLTP order is:

1. `20261110_purchase_requests.sql`
2. `20261110_reviews.sql`
3. `20261111_student_id_length.sql`
4. `20261112_transaction_events.sql`
5. `20261113_user_favorites.sql` — DB-6A.
6. `20261113_product_reports.sql` — DB-6B.
7. `20261113_db6c_moderation.sql` — DB-6C.
8. `20261113_db6d_role_assignment_events.sql` — DB-6D.
9. `20261120_review_moderation.sql`.
10. `20261121_review_escalation_history.sql`.

The last two scripts are one-shot and must each be applied exactly once. Do not run the SQL Server migration sequence against the DWH database. For an existing legacy DWH, use the separate SCD2 procedure in §7.

Before **each** file, have the DBA verify the connection target:

~~~sql
SELECT @@SERVERNAME AS server_name, DB_NAME() AS database_name;
~~~

Then execute only the approved migration file against the approved OLTP database, using the separate migration/operator identity. With Windows Authentication, the command shape is:

~~~powershell
sqlcmd -S "<approved_server>" -d "<approved_database>" -E -b -i "database_scripts/migrations/<approved_migration_file>.sql"
~~~

Replace the file placeholder with exactly one pending path from the ordered list above. Check the exit code and full output before proceeding to the next file. Use the approved secret-management method if SQL Authentication is required; do not place passwords in source control or this runbook. `-b` makes `sqlcmd` return a failure exit code on SQL errors. Never pipe output through a command that hides a non-zero status.

- [ ] Each older migration completed and verified before its dependents.
- [ ] DB-6A completed before DB-6B; DB-6B before DB-6C; DB-6C before DB-6D.
- [ ] Review Moderation completed before Escalation History.
- [ ] Record each exact file, deployed commit, target database, execution time, operator, and result.

The SQL Server CI workflow runs the ordered OLTP sequence against a fresh disposable database, repeats only the DB-6 migrations documented as idempotent, and executes the review moderation/escalation migrations once. It also checks legacy escalation backfill and append-only triggers. The DWH SCD2 upgrade has its own disposable legacy-schema database. CI does not replace a production backup, restore test, starting-state review, or controlled rollout.

**Never run** `database_scripts/01_init_schema.sql` or `02_seed_reference_data.sql` as a substitute for these migrations on an existing database. The base schema contains destructive reset behavior. Docker `db-init` is a local initialization check and does not run these migrations automatically.

## 5. Verify the schema and application

After the migration sequence, verify at minimum that the following objects exist:

- DB-6A: `dbo.USER_FAVORITES`.
- DB-6B: `dbo.PRODUCT_REPORTS`.
- DB-6C: `dbo.ROLES`, `dbo.USER_ROLE_ASSIGNMENTS`, `dbo.MODERATION_ACTIONS`, `dbo.PRODUCT_MODERATION`.
- DB-6D: `dbo.USER_ROLE_ASSIGNMENT_EVENTS`.

Also inspect the named foreign keys, check constraints, filtered unique indexes, and DB-6C report status constraint in SQL Server metadata. A table-exists check alone is insufficient.

For review moderation and escalation history, additionally verify:

- [ ] `dbo.REVIEW_REPORTS`, `dbo.REVIEW_MODERATION`, and `dbo.REVIEW_MODERATION_ACTIONS` exist with their declared primary keys, foreign keys, unique constraint, status/action checks, and required indexes.
- [ ] `UX_ReviewReports_ReporterReviewActive` is unique and filtered to active report statuses.
- [ ] Both `TR_ReviewModerationActions_BlockUpdate` and `TR_ReviewModerationActions_BlockDelete` are enabled; direct UPDATE and DELETE attempts fail while INSERT succeeds.
- [ ] `dbo.REVIEW_REPORT_ESCALATIONS`, its primary/foreign keys, `CHK_ReviewReportEscalations_LegacyIdentity`, and `IX_ReviewReportEscalations_ReportCreated` exist.
- [ ] A pre-migration unresolved escalation produces a legacy event preserving `resolution_note` as `reason`, with `is_legacy = 1`, `actor_user_id IS NULL`, and `created_at IS NULL`; the report's final-resolution fields are cleared. Non-escalated/finalized reports have no backfilled event and remain unchanged.
- [ ] `TR_ReviewReportEscalations_BlockUpdate` and `TR_ReviewReportEscalations_BlockDelete` are enabled; valid new events insert, multiple events per report are accepted, invalid actor/timestamp/FK inserts fail, and UPDATE/DELETE fail.

- [ ] Backend health endpoint responds successfully.
- [ ] Normal authenticated account can read its own permissions and receives no elevated roles unless assignments exist.
- [ ] Authenticated non-admin account receives 403 from Admin Controls endpoints.
- [ ] Public product listing/detail surfaces continue respecting active moderation holds.
- [ ] Existing transactions and seller-owned listing statuses remain unchanged by report intake.
- [ ] Review server and application logs for SQL errors, lock timeouts, and failed requests.

The first ADMIN bootstrap is a separate, explicitly approved operator action described in [DB-6C Moderator Bootstrap](DB6C_MODERATOR_BOOTSTRAP_RUNBOOK.md). Verify the target account and approval ticket before running the one-time bootstrap script. The DB-6D application audit table records subsequent admin-managed grants/revocations; preserve the bootstrap execution result in the operator change record.

## 6. Recovery and rollback boundaries

Most older migrations are additive and some are explicitly idempotent, but the review moderation/escalation migrations are one-shot and no general down-migration sequence is provided. Do not improvise by dropping tables, constraints, or indexes after a partial failure.

- Stop the rollout on the first SQL error; do not continue to later migrations.
- Keep application deployment and database migration decisions coordinated. Do not run newer application code against a partially migrated database.
- Have the DBA assess whether a forward corrective migration is safer than restoring.
- If restore is required, use the verified recovery procedure and explicitly account for application writes that occurred after the backup. Never perform a blind restore that silently discards newer business data.
- Preserve SQL output, application logs, backup metadata, and the change record.

Do not use `--drop-dwh`; these OLTP migrations do not require a DWH rebuild.

## 7. DWH SCD2 upgrade (separate database)

For an existing DWH with the pre-SCD2 `dbo.dim_product` schema:

- [ ] Confirm the target is the approved `ChoTroUIT_DWH` database, not OLTP.
- [ ] Stop ETL/scheduler writes, take and verify a restorable DWH backup, and confirm the legacy `dbo.dim_product` shape.
- [ ] Run only `database_scripts/migrations/20261111_dwh_product_scd2.sql` once using the migration identity and `sqlcmd -b`.
- [ ] Verify `source_updated_at`, `effective_from`, `effective_to`, and `is_current`; check legacy rows were retained and initialized using `listed_at`.
- [ ] Verify `CHK_dim_product_effective_window`, `CHK_dim_product_current_window`, `UX_dim_product_current` (filtered unique on `is_current = 1`), and `IX_dim_product_natural_effective`.
- [ ] Resume ETL only after the schema and current-version uniqueness checks pass.

If execution fails or its completion is uncertain, stop ETL and do not rerun blindly. Have the DBA inspect transaction outcome and schema; restore the verified backup or apply an approved forward correction. Do not use `--drop-dwh` as a migration rollback.

## 8. Final approval record

Production rollout is complete only when the deployment owner records: target server/database, deployed commit, backup and restore verification, confirmed backend principal, permission test, each applicable migration outcome, schema checks, application smoke-test results, initial ADMIN approval (if enabled), and recovery decision.

A green GitHub workflow proves tests against an isolated disposable database. It does not prove production identity, production schema state, backup recoverability, or deployment approval.
