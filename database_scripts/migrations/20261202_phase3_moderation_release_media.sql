-- Phase 3: append-only review-release history and product media lifecycle.
SET QUOTED_IDENTIFIER ON;
SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRY
    BEGIN TRANSACTION;

    IF OBJECT_ID(N'dbo.REVIEW_REPORTS', N'U') IS NULL
        THROW 52001, 'Migration precondition failed: dbo.REVIEW_REPORTS is missing.', 1;
    IF OBJECT_ID(N'dbo.USERS', N'U') IS NULL
        THROW 52002, 'Migration precondition failed: dbo.USERS is missing.', 1;
    IF OBJECT_ID(N'dbo.PRODUCTS', N'U') IS NULL
        THROW 52003, 'Migration precondition failed: dbo.PRODUCTS is missing.', 1;

    IF OBJECT_ID(N'dbo.REVIEW_REPORT_RELEASES', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.REVIEW_REPORT_RELEASES (
            release_id BIGINT IDENTITY(1,1) NOT NULL,
            report_id BIGINT NOT NULL,
            actor_user_id INT NOT NULL,
            reason NVARCHAR(1000) NOT NULL,
            created_at DATETIME2(0) NOT NULL
                CONSTRAINT DF_ReviewReportReleases_CreatedAt DEFAULT SYSUTCDATETIME(),
            CONSTRAINT PK_ReviewReportReleases PRIMARY KEY CLUSTERED (release_id),
            CONSTRAINT FK_ReviewReportReleases_Report
                FOREIGN KEY (report_id) REFERENCES dbo.REVIEW_REPORTS(report_id)
                ON DELETE NO ACTION,
            CONSTRAINT FK_ReviewReportReleases_Actor
                FOREIGN KEY (actor_user_id) REFERENCES dbo.USERS(user_id)
                ON DELETE NO ACTION,
            CONSTRAINT CHK_ReviewReportReleases_Reason CHECK (LEN(LTRIM(RTRIM(reason))) > 0)
        );
        CREATE INDEX IX_ReviewReportReleases_ReportCreated
            ON dbo.REVIEW_REPORT_RELEASES (report_id, created_at DESC, release_id DESC);
        CREATE INDEX IX_ReviewReportReleases_ActorCreated
            ON dbo.REVIEW_REPORT_RELEASES (actor_user_id, created_at DESC, release_id DESC);

        EXEC(N'
            CREATE TRIGGER dbo.TR_ReviewReportReleases_BlockUpdate
            ON dbo.REVIEW_REPORT_RELEASES
            AFTER UPDATE
            AS
            BEGIN
                SET NOCOUNT ON;
                THROW 52004, ''Review report release history is append-only; UPDATE is prohibited.'', 1;
            END;
        ');
        EXEC(N'
            CREATE TRIGGER dbo.TR_ReviewReportReleases_BlockDelete
            ON dbo.REVIEW_REPORT_RELEASES
            AFTER DELETE
            AS
            BEGIN
                SET NOCOUNT ON;
                THROW 52005, ''Review report release history is append-only; DELETE is prohibited.'', 1;
            END;
        ');
    END;

    IF OBJECT_ID(N'dbo.PRODUCT_MEDIA', N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.PRODUCT_MEDIA (
            media_id BIGINT IDENTITY(1,1) NOT NULL,
            product_id INT NOT NULL,
            uploader_user_id INT NOT NULL,
            object_key VARCHAR(512) NOT NULL,
            content_type VARCHAR(32) NOT NULL,
            size_bytes BIGINT NOT NULL,
            width INT NOT NULL,
            height INT NOT NULL,
            sort_order INT NOT NULL,
            is_cover BIT NOT NULL CONSTRAINT DF_ProductMedia_IsCover DEFAULT (0),
            lifecycle VARCHAR(16) NOT NULL CONSTRAINT DF_ProductMedia_Lifecycle DEFAULT ('Active'),
            alt_text NVARCHAR(500) NULL,
            created_at DATETIME2(0) NOT NULL CONSTRAINT DF_ProductMedia_CreatedAt DEFAULT SYSUTCDATETIME(),
            CONSTRAINT PK_ProductMedia PRIMARY KEY CLUSTERED (media_id),
            CONSTRAINT FK_ProductMedia_Product
                FOREIGN KEY (product_id) REFERENCES dbo.PRODUCTS(product_id)
                ON DELETE NO ACTION,
            CONSTRAINT FK_ProductMedia_Uploader
                FOREIGN KEY (uploader_user_id) REFERENCES dbo.USERS(user_id)
                ON DELETE NO ACTION,
            CONSTRAINT UQ_ProductMedia_ObjectKey UNIQUE (object_key),
            CONSTRAINT CHK_ProductMedia_ContentType
                CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
            CONSTRAINT CHK_ProductMedia_Size CHECK (size_bytes > 0),
            CONSTRAINT CHK_ProductMedia_Dimensions CHECK (width > 0 AND height > 0),
            CONSTRAINT CHK_ProductMedia_Lifecycle
                CHECK (lifecycle IN ('Active', 'PendingDeletion', 'Deleted'))
        );
        CREATE UNIQUE INDEX UX_ProductMedia_ProductSortActive
            ON dbo.PRODUCT_MEDIA (product_id, sort_order)
            WHERE lifecycle = 'Active';
        CREATE UNIQUE INDEX UX_ProductMedia_ProductCoverActive
            ON dbo.PRODUCT_MEDIA (product_id)
            WHERE lifecycle = 'Active' AND is_cover = 1;
        CREATE INDEX IX_ProductMedia_ProductLifecycleSort
            ON dbo.PRODUCT_MEDIA (product_id, lifecycle, sort_order);
    END;

    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0
        ROLLBACK TRANSACTION;
    THROW;
END CATCH;
