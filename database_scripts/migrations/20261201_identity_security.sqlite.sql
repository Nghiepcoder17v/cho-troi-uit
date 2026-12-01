-- SQLite companion migration used by unit tests and local SQLite deployments.
-- Existing accounts remain unverified; no verification timestamp is backfilled.
ALTER TABLE users ADD COLUMN email_verified_at DATETIME NULL;
ALTER TABLE users ADD COLUMN pending_email VARCHAR(100) NULL;
ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0;

CREATE TABLE email_verification_tokens (
    token_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    target_email VARCHAR(100) NOT NULL,
    purpose VARCHAR(16) NOT NULL,
    created_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL,
    consumed_at DATETIME NULL,
    invalidated_at DATETIME NULL,
    CONSTRAINT CHK_EmailVerificationTokens_Purpose
        CHECK (purpose IN ('verify', 'change')),
    CONSTRAINT CHK_EmailVerificationTokens_Expiration
        CHECK (expires_at > created_at),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE NO ACTION
);

CREATE INDEX IX_EmailVerificationTokens_UserPurposeCreated
    ON email_verification_tokens (user_id, purpose, created_at DESC);

CREATE TABLE rate_limit_buckets (
    bucket_key VARCHAR(64) NOT NULL PRIMARY KEY,
    window_start DATETIME NOT NULL,
    request_count INTEGER NOT NULL,
    CONSTRAINT CHK_RateLimitBuckets_RequestCount CHECK (request_count > 0)
);

CREATE INDEX IX_RateLimitBuckets_WindowStart
    ON rate_limit_buckets (window_start);
