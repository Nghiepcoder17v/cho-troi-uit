-- Chợ Trời UIT: forward-only review moderation schema.
-- Adds dedicated review reports, effective moderation state, and append-only audit history.
-- Preserves all existing reviews and product moderation data.
-- Security boundary: ordinary application credentials must use INSERT/SELECT only for
-- REVIEW_MODERATION_ACTIONS. Trigger management and maintenance operations are outside
-- normal application authorization and require database-administrator control.
-- Database owners/sysadmins can perform maintenance that bypasses normal application controls.
SET QUOTED_IDENTIFIER ON;
SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    IF OBJECT_ID(N'dbo.REVIEWS', N'U') IS NULL
        THROW 51001, 'Migration precondition failed: dbo.REVIEWS is missing.', 1;

    IF OBJECT_ID(N'dbo.USERS', N'U') IS NULL
        THROW 51002, 'Migration precondition failed: dbo.USERS is missing.', 1;

    IF OBJECT_ID(N'dbo.REVIEW_REPORTS', N'U') IS NOT NULL
        OR OBJECT_ID(N'dbo.REVIEW_MODERATION', N'U') IS NOT NULL
        OR OBJECT_ID(N'dbo.REVIEW_MODERATION_ACTIONS', N'U') IS NOT NULL
        THROW 51003, 'Migration aborted: one or more review moderation tables already exist.', 1;

    CREATE TABLE dbo.REVIEW_REPORTS (
        report_id BIGINT IDENTITY(1,1) NOT NULL,
        review_id INT NOT NULL,
        reporter_user_id INT NOT NULL,
        reason_code VARCHAR(32) NOT NULL,
        description NVARCHAR(500) NULL,
        status VARCHAR(16) NOT NULL
            CONSTRAINT DF_ReviewReports_Status DEFAULT 'Submitted',
        assigned_moderator_user_id INT NULL,
        review_started_at DATETIME2(0) NULL,
        resolution_code VARCHAR(32) NULL,
        resolution_note NVARCHAR(1000) NULL,
        submitted_at DATETIME2(0) NOT NULL
            CONSTRAINT DF_ReviewReports_SubmittedAt DEFAULT SYSUTCDATETIME(),
        updated_at DATETIME2(0) NOT NULL
            CONSTRAINT DF_ReviewReports_UpdatedAt DEFAULT SYSUTCDATETIME(),
        resolved_at DATETIME2(0) NULL,
        CONSTRAINT PK_ReviewReports PRIMARY KEY CLUSTERED (report_id),
        CONSTRAINT FK_ReviewReports_Review
            FOREIGN KEY (review_id) REFERENCES dbo.REVIEWS(review_id)
            ON DELETE NO ACTION,
        CONSTRAINT FK_ReviewReports_Reporter
            FOREIGN KEY (reporter_user_id) REFERENCES dbo.USERS(user_id)
            ON DELETE NO ACTION,
        CONSTRAINT FK_ReviewReports_AssignedModerator
            FOREIGN KEY (assigned_moderator_user_id) REFERENCES dbo.USERS(user_id)
            ON DELETE NO ACTION,
        CONSTRAINT UQ_ReviewReports_ReviewReport
            UNIQUE (review_id, report_id),
        CONSTRAINT CHK_ReviewReports_Status CHECK (
            status IN ('Submitted', 'InReview', 'Escalated', 'Dismissed', 'Actioned')
        )
    );

    CREATE TABLE dbo.REVIEW_MODERATION (
        review_id INT NOT NULL,
        status VARCHAR(16) NOT NULL,
        updated_by_user_id INT NOT NULL,
        reason NVARCHAR(1000) NOT NULL,
        created_at DATETIME2(0) NOT NULL
            CONSTRAINT DF_ReviewModeration_CreatedAt DEFAULT SYSUTCDATETIME(),
        updated_at DATETIME2(0) NOT NULL
            CONSTRAINT DF_ReviewModeration_UpdatedAt DEFAULT SYSUTCDATETIME(),
        CONSTRAINT PK_ReviewModeration PRIMARY KEY CLUSTERED (review_id),
        CONSTRAINT FK_ReviewModeration_Review
            FOREIGN KEY (review_id) REFERENCES dbo.REVIEWS(review_id)
            ON DELETE NO ACTION,
        CONSTRAINT FK_ReviewModeration_UpdatedBy
            FOREIGN KEY (updated_by_user_id) REFERENCES dbo.USERS(user_id)
            ON DELETE NO ACTION,
        CONSTRAINT CHK_ReviewModeration_Status CHECK (
            status IN ('Visible', 'Hidden')
        )
    );

    CREATE TABLE dbo.REVIEW_MODERATION_ACTIONS (
        moderation_action_id BIGINT IDENTITY(1,1) NOT NULL,
        review_id INT NOT NULL,
        report_id BIGINT NULL,
        administrator_id INT NOT NULL,
        action_type VARCHAR(16) NOT NULL,
        reason NVARCHAR(1000) NOT NULL,
        created_at DATETIME2(0) NOT NULL
            CONSTRAINT DF_ReviewModerationActions_CreatedAt DEFAULT SYSUTCDATETIME(),
        CONSTRAINT PK_ReviewModerationActions PRIMARY KEY CLUSTERED (moderation_action_id),
        CONSTRAINT FK_ReviewModerationActions_Review
            FOREIGN KEY (review_id) REFERENCES dbo.REVIEWS(review_id)
            ON DELETE NO ACTION,
        CONSTRAINT FK_ReviewModerationActions_Administrator
            FOREIGN KEY (administrator_id) REFERENCES dbo.USERS(user_id)
            ON DELETE NO ACTION,
        CONSTRAINT FK_ReviewModerationActions_ReviewReport
            FOREIGN KEY (review_id, report_id)
            REFERENCES dbo.REVIEW_REPORTS(review_id, report_id)
            ON DELETE NO ACTION,
        CONSTRAINT CHK_ReviewModerationActions_ActionType CHECK (
            action_type IN ('Hide', 'Restore')
        )
    );

    CREATE INDEX IX_ReviewReports_ReviewSubmitted
        ON dbo.REVIEW_REPORTS (review_id, submitted_at DESC, report_id DESC);

    CREATE INDEX IX_ReviewReports_StatusSubmitted
        ON dbo.REVIEW_REPORTS (status, submitted_at ASC, report_id ASC);

    CREATE INDEX IX_ReviewReports_ReporterSubmitted
        ON dbo.REVIEW_REPORTS (reporter_user_id, submitted_at DESC, report_id DESC);

    CREATE UNIQUE INDEX UX_ReviewReports_ReporterReviewActive
        ON dbo.REVIEW_REPORTS (reporter_user_id, review_id)
        WHERE status IN ('Submitted', 'InReview', 'Escalated');

    CREATE INDEX IX_ReviewModerationActions_ReviewCreated
        ON dbo.REVIEW_MODERATION_ACTIONS
            (review_id, created_at DESC, moderation_action_id DESC);

    CREATE INDEX IX_ReviewModerationActions_ReportCreated
        ON dbo.REVIEW_MODERATION_ACTIONS
            (report_id, created_at DESC, moderation_action_id DESC);

    IF OBJECT_ID(N'dbo.TR_ReviewModerationActions_BlockUpdate', N'TR') IS NOT NULL
        THROW 51004, 'Migration aborted: review moderation update trigger already exists.', 1;

    EXEC(N'
        CREATE TRIGGER dbo.TR_ReviewModerationActions_BlockUpdate
        ON dbo.REVIEW_MODERATION_ACTIONS
        AFTER UPDATE
        AS
        BEGIN
            SET NOCOUNT ON;
            THROW 51005, ''Review moderation action history is append-only; UPDATE is prohibited.'', 1;
        END;
    ');

    IF OBJECT_ID(N'dbo.TR_ReviewModerationActions_BlockDelete', N'TR') IS NOT NULL
        THROW 51005, 'Migration aborted: review moderation delete trigger already exists.', 1;

    EXEC(N'
        CREATE TRIGGER dbo.TR_ReviewModerationActions_BlockDelete
        ON dbo.REVIEW_MODERATION_ACTIONS
        AFTER DELETE
        AS
        BEGIN
            SET NOCOUNT ON;
            THROW 51006, ''Review moderation action history is append-only; DELETE is prohibited.'', 1;
        END;
    ');

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
