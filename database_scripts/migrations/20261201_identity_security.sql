-- Additive identity verification, session versioning, and shared rate-limit state.
-- Existing accounts deliberately remain unverified (email_verified_at stays NULL).
SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    IF OBJECT_ID(N'dbo.USERS', N'U') IS NULL
        THROW 51001, 'Migration precondition failed: dbo.USERS is missing.', 1;

    IF COL_LENGTH(N'dbo.USERS', N'email_verified_at') IS NOT NULL
        OR COL_LENGTH(N'dbo.USERS', N'pending_email') IS NOT NULL
        OR COL_LENGTH(N'dbo.USERS', N'session_version') IS NOT NULL
        OR OBJECT_ID(N'dbo.EMAIL_VERIFICATION_TOKENS', N'U') IS NOT NULL
        OR OBJECT_ID(N'dbo.RATE_LIMIT_BUCKETS', N'U') IS NOT NULL
        THROW 51002, 'Migration aborted: identity security schema already exists.', 1;

    ALTER TABLE dbo.USERS ADD email_verified_at DATETIME2(0) NULL;
    ALTER TABLE dbo.USERS ADD pending_email VARCHAR(100) NULL;
    ALTER TABLE dbo.USERS ADD session_version INT NOT NULL
        CONSTRAINT DF_Users_SessionVersion DEFAULT (0) WITH VALUES;

    CREATE TABLE dbo.EMAIL_VERIFICATION_TOKENS (
        token_id BIGINT IDENTITY(1,1) NOT NULL,
        user_id INT NOT NULL,
        token_hash VARCHAR(64) NOT NULL,
        target_email VARCHAR(100) NOT NULL,
        purpose VARCHAR(16) NOT NULL,
        created_at DATETIME2(0) NOT NULL,
        expires_at DATETIME2(0) NOT NULL,
        consumed_at DATETIME2(0) NULL,
        invalidated_at DATETIME2(0) NULL,
        CONSTRAINT PK_EmailVerificationTokens PRIMARY KEY CLUSTERED (token_id),
        CONSTRAINT FK_EmailVerificationTokens_User FOREIGN KEY (user_id)
            REFERENCES dbo.USERS(user_id) ON DELETE NO ACTION,
        CONSTRAINT UQ_EmailVerificationTokens_TokenHash UNIQUE (token_hash),
        CONSTRAINT CHK_EmailVerificationTokens_Purpose
            CHECK (purpose IN ('verify', 'change')),
        CONSTRAINT CHK_EmailVerificationTokens_Expiration CHECK (expires_at > created_at)
    );

    CREATE INDEX IX_EmailVerificationTokens_UserPurposeCreated
        ON dbo.EMAIL_VERIFICATION_TOKENS (user_id, purpose, created_at DESC);

    CREATE TABLE dbo.RATE_LIMIT_BUCKETS (
        bucket_key VARCHAR(64) NOT NULL,
        window_start DATETIME2(0) NOT NULL,
        request_count INT NOT NULL,
        CONSTRAINT PK_RateLimitBuckets PRIMARY KEY CLUSTERED (bucket_key),
        CONSTRAINT CHK_RateLimitBuckets_RequestCount CHECK (request_count > 0)
    );

    CREATE INDEX IX_RateLimitBuckets_WindowStart
        ON dbo.RATE_LIMIT_BUCKETS (window_start);

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
