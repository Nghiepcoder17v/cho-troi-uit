# Identity & Security Operations

## Authentication architecture

The API uses an `HttpOnly`, `Secure`, `SameSite=Lax` HS256 JWT cookie. The
signing algorithm is fixed in code; `JWT_SECRET` is required and must contain
at least 32 characters. Tokens require `sub`, `iat`, `exp`, and `ver` claims.
Every protected request loads the user and compares `ver` with
`users.session_version` in the shared database.

Logout and password change increment `session_version`, revoking all old tokens
across devices and application instances. Tokens created before this migration
do not contain `ver` and are rejected. Email verification and resend endpoints
are the only routes usable by an authenticated but unverified account, along
with logout and the password-confirmed email-change request.

## UIT email ownership

Registration accepts only normalized `@gm.uit.edu.vn` addresses. The database
migration adds a nullable `email_verified_at` without backfilling existing
accounts; all pre-existing users therefore require verification. A new
registration receives a cryptographically random, single-use token with a
configurable expiration. Only its SHA-256 hash is persisted. Reissue and email
change invalidate outstanding tokens for that account.

The public verification route consumes the token atomically. Email changes keep
the current address active until the new address is verified. Requesting the
change requires a valid current session and current password. If a legacy user
cannot access their old inbox, they can log in, request an email change using
their password from the restricted verification screen, and verify the new
address. The pending address must use the account's own 8-digit student ID as
the local part of `@gm.uit.edu.vn`.

All authenticated marketplace operations require `email_verified_at` to be
set. A verified account's email remains unchanged when an update is requested;
the account must use the emailed link to apply the new address.

## Email delivery

The backend uses a small SMTP adapter based on Python's standard library. It
requires `FRONTEND_BASE_URL`, `SMTP_HOST`, `SMTP_FROM`, and a reachable SMTP
service. `SMTP_PORT` defaults to 587; `SMTP_USERNAME` and `SMTP_PASSWORD` are
optional for providers that do not require authentication. Credentials belong
in a secret manager or untracked environment file, never in source control.

Email delivery failures return a generic `503`; token material is never
included in API responses or logs. Registration and token state remain saved
so the user can log in and retry sending. Automated tests inject an in-memory
fake sender and do not send real email.

## Shared rate limiting

Rate-limit state is stored in `RATE_LIMIT_BUCKETS` in the configured OLTP
database, not process memory. Atomic database updates are shared by workers and
instances. IP and account identifiers are HMACed with a key derived from
`JWT_SECRET`; raw email addresses and IP addresses are not written to the
table. Account-level limits complement IP limits to resist simple IP rotation.
For a recognized verification token, the verification account limit uses the
associated user ID; unknown or invalid token guesses fall back to the token
hash so invalid guesses remain IP-protected without exposing account identity.
The API returns `429` and `Retry-After` when a limit is exceeded.

`RATE_LIMIT_WINDOW_SECONDS` sets the fixed window. Per-policy limits can be
configured with `RATE_LIMIT_<POLICY>_IP` and
`RATE_LIMIT_<POLICY>_ACCOUNT` for `REGISTER`, `LOGIN`,
`RESEND_VERIFICATION`, `VERIFY_EMAIL`, `EMAIL_CHANGE`, `CHANGE_PASSWORD`,
`LOGOUT`, and `REVIEW_REPORT`. Defaults are 60 IP requests and 10 account
requests per 900-second window. Expired buckets are cleaned opportunistically.

Because rate limiting is fail-closed, deploy the schema migration to every
database before enabling the updated API. No Redis service is required.

## Migration and deployment

The forward-only SQL Server migration is
`database_scripts/migrations/20261201_identity_security.sql`. Apply it after
the existing OLTP migrations, including
`20261121_review_escalation_history.sql`. The SQLite companion migration is
`20261201_identity_security.sqlite.sql`; SQLite automated tests also exercise
legacy-account state.

The Docker Compose initialization script applies the new migration only when
all added columns and tables are absent, skips it when the complete schema
exists, and fails on a partial schema. The SQL Server integration release gate
applies the migration to its disposable test database and verifies a seeded
legacy account remains unverified. Never run the initial schema reset script
against a database with data to preserve.

Before deploying the API, apply and verify the migration on a dedicated
non-production database and configure SMTP plus all required environment
variables. This task does not run a migration against any local, shared, or
production database. Production email delivery has not been verified without
deployment SMTP credentials.
