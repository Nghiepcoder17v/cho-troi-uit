-- SQLite companion schema for review escalation history.
-- Foreign keys must be enabled by the application or test harness.

CREATE TABLE IF NOT EXISTS review_report_escalations (
    escalation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    actor_user_id INTEGER NULL,
    reason VARCHAR(1000) NULL,
    created_at DATETIME NULL,
    is_legacy INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (report_id)
        REFERENCES review_reports(report_id)
        ON DELETE NO ACTION,
    FOREIGN KEY (actor_user_id)
        REFERENCES users(user_id)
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

CREATE INDEX IF NOT EXISTS IX_ReviewReportEscalations_ReportCreated
    ON review_report_escalations (
        report_id,
        created_at DESC,
        escalation_id DESC
    );

-- Preserve existing Escalated rows without inventing an actor or timestamp.
INSERT INTO review_report_escalations (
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
    1
FROM review_reports
WHERE status = 'Escalated'
  AND resolution_code = 'Escalated'
  AND resolved_at IS NULL
  AND NOT EXISTS (
      SELECT 1
      FROM review_report_escalations AS escalation
      WHERE escalation.report_id = review_reports.report_id
        AND escalation.is_legacy = 1
  );

UPDATE review_reports
SET
    resolution_code = NULL,
    resolution_note = NULL,
    resolved_at = NULL
WHERE status = 'Escalated'
  AND resolution_code = 'Escalated'
  AND resolved_at IS NULL;

CREATE TRIGGER IF NOT EXISTS TR_ReviewReportEscalations_BlockUpdate
BEFORE UPDATE ON review_report_escalations
BEGIN
    SELECT RAISE(
        ABORT,
        'Review report escalation history is append-only'
    );
END;

CREATE TRIGGER IF NOT EXISTS TR_ReviewReportEscalations_BlockDelete
BEFORE DELETE ON review_report_escalations
BEGIN
    SELECT RAISE(
        ABORT,
        'Review report escalation history is append-only'
    );
END;
