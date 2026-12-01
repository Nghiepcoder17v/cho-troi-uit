-- SQLite companion for Phase 3 release audit and product media lifecycle.

CREATE TABLE IF NOT EXISTS review_report_releases (
    release_id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    actor_user_id INTEGER NOT NULL,
    reason VARCHAR(1000) NOT NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY (report_id) REFERENCES review_reports(report_id) ON DELETE NO ACTION,
    FOREIGN KEY (actor_user_id) REFERENCES users(user_id) ON DELETE NO ACTION,
    CONSTRAINT CHK_ReviewReportReleases_Reason CHECK (length(trim(reason)) > 0)
);

CREATE INDEX IF NOT EXISTS IX_ReviewReportReleases_ReportCreated
    ON review_report_releases (report_id, created_at DESC, release_id DESC);
CREATE INDEX IF NOT EXISTS IX_ReviewReportReleases_ActorCreated
    ON review_report_releases (actor_user_id, created_at DESC, release_id DESC);

CREATE TRIGGER IF NOT EXISTS TR_ReviewReportReleases_BlockUpdate
BEFORE UPDATE ON review_report_releases
BEGIN
    SELECT RAISE(ABORT, 'Review report release history is append-only');
END;

CREATE TRIGGER IF NOT EXISTS TR_ReviewReportReleases_BlockDelete
BEFORE DELETE ON review_report_releases
BEGIN
    SELECT RAISE(ABORT, 'Review report release history is append-only');
END;

CREATE TABLE IF NOT EXISTS product_media (
    media_id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    uploader_user_id INTEGER NOT NULL,
    object_key VARCHAR(512) NOT NULL UNIQUE,
    content_type VARCHAR(32) NOT NULL,
    size_bytes BIGINT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    sort_order INTEGER NOT NULL,
    is_cover INTEGER NOT NULL DEFAULT 0,
    lifecycle VARCHAR(16) NOT NULL DEFAULT 'Active',
    alt_text VARCHAR(500) NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(product_id) ON DELETE NO ACTION,
    FOREIGN KEY (uploader_user_id) REFERENCES users(user_id) ON DELETE NO ACTION,
    CONSTRAINT CHK_ProductMedia_ContentType
        CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
    CONSTRAINT CHK_ProductMedia_Size CHECK (size_bytes > 0),
    CONSTRAINT CHK_ProductMedia_Dimensions CHECK (width > 0 AND height > 0),
    CONSTRAINT CHK_ProductMedia_Lifecycle
        CHECK (lifecycle IN ('Active', 'PendingDeletion', 'Deleted'))
);

CREATE UNIQUE INDEX IF NOT EXISTS UX_ProductMedia_ProductSortActive
    ON product_media (product_id, sort_order)
    WHERE lifecycle = 'Active';
CREATE UNIQUE INDEX IF NOT EXISTS UX_ProductMedia_ProductCoverActive
    ON product_media (product_id)
    WHERE lifecycle = 'Active' AND is_cover = 1;
CREATE INDEX IF NOT EXISTS IX_ProductMedia_ProductLifecycleSort
    ON product_media (product_id, lifecycle, sort_order);
