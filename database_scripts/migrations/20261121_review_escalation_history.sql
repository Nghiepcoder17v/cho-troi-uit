-- Chợ Trời UIT: append-only escalation history for review reports.
SET QUOTED_IDENTIFIER ON;
SET NOCOUNT ON;
SET XACT_ABORT ON;
SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    IF OBJECT_ID(N'dbo.REVIEW_REPORT_ESCALATIONS', N'U') IS NOT NULL
        THROW 51020, 'Migration aborted: dbo.REVIEW_REPORT_ESCALATIONS already exists.', 1;

    IF OBJECT_ID(N'dbo.REVIEW_REPORTS', N'U') IS NULL
        THROW 51021, 'Migration precondition failed: dbo.REVIEW_REPORTS is missing.', 1;

    IF OBJECT_ID(N'dbo.USERS', N'U') IS NULL
        THROW 51022, 'Migration precondition failed: dbo.USERS is missing.', 1;

    CREATE TABLE dbo.REVIEW_REPORT_ESCALATIONS (
        escalation_id BIGINT IDENTITY(1,1) NOT NULL,
        report_id BIGINT NOT NULL,
        actor_user_id INT NULL,
        reason NVARCHAR(1000) NULL,
        created_at DATETIME2(0) NULL,
        is_legacy BIT NOT NULL
            CONSTRAINT DF_ReviewReportEscalations_IsLegacy DEFAULT (0),
        CONSTRAINT PK_ReviewReportEscalations
            PRIMARY KEY CLUSTERED (escalation_id),
        CONSTRAINT FK_ReviewReportEscalations_Report
            FOREIGN KEY (report_id)
            REFERENCES dbo.REVIEW_REPORTS(report_id)
            ON DELETE NO ACTION,
        CONSTRAINT FK_ReviewReportEscalations_Actor
            FOREIGN KEY (actor_user_id)
            REFERENCES dbo.USERS(user_id)
            ON DELETE NO ACTION,
        CONSTRAINT CHK_ReviewReportEscalations_LegacyIdentity CHECK (
            (is_legacy = 1 AND actor_user_id IS NULL AND created_at IS NULL)
            OR (
                is_legacy = 0
                AND actor_user_id IS NOT NULL
                AND reason IS NOT NULL
                AND created_at IS NOT NULL
            )
        )
    );

    CREATE INDEX IX_ReviewReportEscalations_ReportCreated
        ON dbo.REVIEW_REPORT_ESCALATIONS
            (report_id, created_at DESC, escalation_id DESC);

    INSERT INTO dbo.REVIEW_REPORT_ESCALATIONS (
        report_id,
        actor_user_id,
        reason,
        created_at,
        is_legacy
    )
    SELECT
        report_id,
        NULL,
        resolution_note,
        NULL,
        CONVERT(BIT, 1)
    FROM dbo.REVIEW_REPORTS
    WHERE status = 'Escalated'
      AND resolution_code = 'Escalated'
      AND resolved_at IS NULL;

    UPDATE dbo.REVIEW_REPORTS
    SET
        resolution_code = NULL,
        resolution_note = NULL,
        resolved_at = NULL
    WHERE status = 'Escalated'
      AND resolution_code = 'Escalated'
      AND resolved_at IS NULL;

    IF OBJECT_ID(N'dbo.TR_ReviewReportEscalations_BlockUpdate', N'TR') IS NOT NULL
        THROW 51023, 'Migration aborted: escalation update trigger already exists.', 1;

    EXEC(N'
        CREATE TRIGGER dbo.TR_ReviewReportEscalations_BlockUpdate
        ON dbo.REVIEW_REPORT_ESCALATIONS
        AFTER UPDATE
        AS
        BEGIN
            SET NOCOUNT ON;
            THROW 51024,
                ''Review report escalation history is append-only; UPDATE is prohibited.'',
                1;
        END;
    ');

    IF OBJECT_ID(N'dbo.TR_ReviewReportEscalations_BlockDelete', N'TR') IS NOT NULL
        THROW 51025, 'Migration aborted: escalation delete trigger already exists.', 1;

    EXEC(N'
        CREATE TRIGGER dbo.TR_ReviewReportEscalations_BlockDelete
        ON dbo.REVIEW_REPORT_ESCALATIONS
        AFTER DELETE
        AS
        BEGIN
            SET NOCOUNT ON;
            THROW 51026,
                ''Review report escalation history is append-only; DELETE is prohibited.'',
                1;
        END;
    ');

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
