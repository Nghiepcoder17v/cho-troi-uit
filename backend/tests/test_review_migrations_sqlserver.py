"""SQL Server release-gate assertions for review and DWH migrations."""
from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.sqlserver_integration


def _integration_engine(environment_name: str) -> sa.Engine:
    if os.getenv("RUN_SQLSERVER_INTEGRATION") != "1":
        pytest.skip("Set RUN_SQLSERVER_INTEGRATION=1 to enable SQL Server migration tests.")

    database_url = os.getenv(environment_name)
    if not database_url:
        pytest.fail(f"RUN_SQLSERVER_INTEGRATION=1 but {environment_name} is missing.")
    database_name = make_url(database_url).database or ""
    if not database_name.casefold().endswith("_test"):
        pytest.fail("Refusing to run migration tests outside a database ending in '_test'.")
    return sa.create_engine(database_url, pool_pre_ping=True)


@pytest.fixture(scope="module")
def review_engine():
    engine = _integration_engine("SQLSERVER_TEST_DATABASE_URL")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def dwh_engine():
    engine = _integration_engine("SQLSERVER_DWH_TEST_DATABASE_URL")
    try:
        yield engine
    finally:
        engine.dispose()


def _legacy_report(engine: sa.Engine):
    with engine.connect() as connection:
        return connection.execute(
            sa.text(
                """
                SELECT report_id, review_id, reporter_user_id, status,
                       resolution_code, resolution_note, resolved_at
                FROM dbo.REVIEW_REPORTS
                WHERE description = N'phase2a:legacy-escalated'
                """
            )
        ).mappings().one()


def test_review_moderation_sqlserver_schema(review_engine: sa.Engine):
    expected_tables = {
        "review_reports",
        "review_moderation",
        "review_moderation_actions",
        "review_report_escalations",
    }
    with review_engine.connect() as connection:
        actual_tables = {
            row.name.casefold()
            for row in connection.execute(
                sa.text(
                    """
                    SELECT name FROM sys.tables
                    WHERE schema_id = SCHEMA_ID(N'dbo')
                    """
                )
            )
        }
        assert expected_tables <= actual_tables

        primary_keys = {
            row.name
            for row in connection.execute(
                sa.text(
                    """
                    SELECT name FROM sys.key_constraints
                    WHERE type = 'PK'
                      AND parent_object_id IN (
                          OBJECT_ID(N'dbo.REVIEW_REPORTS'),
                          OBJECT_ID(N'dbo.REVIEW_MODERATION'),
                          OBJECT_ID(N'dbo.REVIEW_MODERATION_ACTIONS'),
                          OBJECT_ID(N'dbo.REVIEW_REPORT_ESCALATIONS')
                      )
                    """
                )
            )
        }
        assert primary_keys == {
            "PK_ReviewReports",
            "PK_ReviewModeration",
            "PK_ReviewModerationActions",
            "PK_ReviewReportEscalations",
        }

        foreign_keys = {
            row.name
            for row in connection.execute(
                sa.text(
                    """
                    SELECT name FROM sys.foreign_keys
                    WHERE parent_object_id IN (
                        OBJECT_ID(N'dbo.REVIEW_REPORTS'),
                        OBJECT_ID(N'dbo.REVIEW_MODERATION'),
                        OBJECT_ID(N'dbo.REVIEW_MODERATION_ACTIONS'),
                        OBJECT_ID(N'dbo.REVIEW_REPORT_ESCALATIONS')
                    )
                    """
                )
            )
        }
        assert {
            "FK_ReviewReports_Review",
            "FK_ReviewReports_Reporter",
            "FK_ReviewReports_AssignedModerator",
            "FK_ReviewModeration_Review",
            "FK_ReviewModeration_UpdatedBy",
            "FK_ReviewModerationActions_Review",
            "FK_ReviewModerationActions_Administrator",
            "FK_ReviewModerationActions_ReviewReport",
            "FK_ReviewReportEscalations_Report",
            "FK_ReviewReportEscalations_Actor",
        } <= foreign_keys

        unique_constraints = {
            row.name
            for row in connection.execute(
                sa.text(
                    """
                    SELECT name FROM sys.key_constraints
                    WHERE type = 'UQ'
                      AND parent_object_id = OBJECT_ID(N'dbo.REVIEW_REPORTS')
                    """
                )
            )
        }
        assert "UQ_ReviewReports_ReviewReport" in unique_constraints

        checks = {
            row.name: row.definition
            for row in connection.execute(
                sa.text(
                    """
                    SELECT name, definition FROM sys.check_constraints
                    WHERE parent_object_id IN (
                        OBJECT_ID(N'dbo.REVIEW_REPORTS'),
                        OBJECT_ID(N'dbo.REVIEW_MODERATION'),
                        OBJECT_ID(N'dbo.REVIEW_MODERATION_ACTIONS'),
                        OBJECT_ID(N'dbo.REVIEW_REPORT_ESCALATIONS')
                    )
                      AND is_disabled = 0 AND is_not_trusted = 0
                    """
                )
            )
        }
        assert {
            "CHK_ReviewReports_Status",
            "CHK_ReviewModeration_Status",
            "CHK_ReviewModerationActions_ActionType",
            "CHK_ReviewReportEscalations_LegacyIdentity",
        } <= checks.keys()
        assert all(
            status in checks["CHK_ReviewReports_Status"]
            for status in ("Submitted", "InReview", "Escalated", "Dismissed", "Actioned")
        )
        assert all(
            status in checks["CHK_ReviewModeration_Status"]
            for status in ("Visible", "Hidden")
        )
        assert all(
            action in checks["CHK_ReviewModerationActions_ActionType"]
            for action in ("Hide", "Restore")
        )

        indexes = {
            row.name: row
            for row in connection.execute(
                sa.text(
                    """
                    SELECT name, is_unique, has_filter, filter_definition
                    FROM sys.indexes
                    WHERE object_id IN (
                        OBJECT_ID(N'dbo.REVIEW_REPORTS'),
                        OBJECT_ID(N'dbo.REVIEW_MODERATION_ACTIONS'),
                        OBJECT_ID(N'dbo.REVIEW_REPORT_ESCALATIONS')
                    )
                    """
                )
            )
        }
        assert {
            "IX_ReviewReports_ReviewSubmitted",
            "IX_ReviewReports_StatusSubmitted",
            "IX_ReviewReports_ReporterSubmitted",
            "UX_ReviewReports_ReporterReviewActive",
            "IX_ReviewModerationActions_ReviewCreated",
            "IX_ReviewModerationActions_ReportCreated",
            "IX_ReviewReportEscalations_ReportCreated",
        } <= indexes.keys()
        filtered = indexes["UX_ReviewReports_ReporterReviewActive"]
        assert filtered.is_unique and filtered.has_filter
        assert all(
            state in filtered.filter_definition
            for state in ("Submitted", "InReview", "Escalated")
        )

        triggers = {
            row.name: row.parent_name
            for row in connection.execute(
                sa.text(
                    """
                    SELECT tr.name, OBJECT_NAME(tr.parent_id) AS parent_name
                    FROM sys.triggers AS tr
                    WHERE tr.parent_id IN (
                        OBJECT_ID(N'dbo.REVIEW_MODERATION_ACTIONS'),
                        OBJECT_ID(N'dbo.REVIEW_REPORT_ESCALATIONS')
                    )
                    """
                )
            )
        }
        assert triggers == {
            "TR_ReviewModerationActions_BlockUpdate": "REVIEW_MODERATION_ACTIONS",
            "TR_ReviewModerationActions_BlockDelete": "REVIEW_MODERATION_ACTIONS",
            "TR_ReviewReportEscalations_BlockUpdate": "REVIEW_REPORT_ESCALATIONS",
            "TR_ReviewReportEscalations_BlockDelete": "REVIEW_REPORT_ESCALATIONS",
        }

        identity_columns = {
            (row.table_name, row.name): (row.type_name, row.is_identity)
            for row in connection.execute(
                sa.text(
                    """
                    SELECT OBJECT_NAME(c.object_id) AS table_name, c.name,
                           TYPE_NAME(c.system_type_id) AS type_name, c.is_identity
                    FROM sys.columns AS c
                    WHERE (c.object_id = OBJECT_ID(N'dbo.REVIEW_REPORTS')
                           AND c.name = N'report_id')
                       OR (c.object_id = OBJECT_ID(N'dbo.REVIEW_MODERATION_ACTIONS')
                           AND c.name = N'moderation_action_id')
                       OR (c.object_id = OBJECT_ID(N'dbo.REVIEW_REPORT_ESCALATIONS')
                           AND c.name = N'escalation_id')
                    """
                )
            )
        }
        assert identity_columns == {
            ("REVIEW_REPORTS", "report_id"): ("bigint", True),
            ("REVIEW_MODERATION_ACTIONS", "moderation_action_id"): ("bigint", True),
            ("REVIEW_REPORT_ESCALATIONS", "escalation_id"): ("bigint", True),
        }


def test_escalation_migration_backfills_only_unresolved_legacy_escalation(
    review_engine: sa.Engine,
):
    legacy = _legacy_report(review_engine)
    assert legacy["status"] == "Escalated"
    assert legacy["resolution_code"] is None
    assert legacy["resolution_note"] is None
    assert legacy["resolved_at"] is None

    with review_engine.connect() as connection:
        event = connection.execute(
            sa.text(
                """
                SELECT actor_user_id, reason, created_at, is_legacy
                FROM dbo.REVIEW_REPORT_ESCALATIONS
                WHERE report_id = :report_id
                """
            ),
            {"report_id": legacy["report_id"]},
        ).mappings().one()
        assert event["actor_user_id"] is None
        assert event["reason"] == "Preserve this legacy escalation reason"
        assert event["created_at"] is None
        assert event["is_legacy"] is True

        unaffected = connection.execute(
            sa.text(
                """
                SELECT report_id, status, resolution_code, resolution_note, resolved_at
                FROM dbo.REVIEW_REPORTS
                WHERE description = N'phase2a:legacy-dismissed'
                """
            )
        ).mappings().one()
        assert unaffected["status"] == "Dismissed"
        assert unaffected["resolution_code"] == "Dismissed"
        assert unaffected["resolution_note"] == "Keep this existing final decision"
        assert unaffected["resolved_at"] is not None
        assert connection.execute(
            sa.text(
                """
                SELECT COUNT(*) FROM dbo.REVIEW_REPORT_ESCALATIONS
                WHERE report_id = :report_id
                """
            ),
            {"report_id": unaffected["report_id"]},
        ).scalar_one() == 0


def test_sqlserver_escalation_constraints_multiple_events_and_append_only(
    review_engine: sa.Engine,
):
    legacy = _legacy_report(review_engine)
    with review_engine.connect() as connection:
        actor_id = legacy["reporter_user_id"]

    with review_engine.begin() as connection:
        new_event_id = connection.execute(
            sa.text(
                """
                INSERT INTO dbo.REVIEW_REPORT_ESCALATIONS
                    (report_id, actor_user_id, reason, created_at)
                OUTPUT INSERTED.escalation_id
                VALUES (:report_id, :actor_id, N'New escalation event', SYSUTCDATETIME())
                """
            ),
            {"report_id": legacy["report_id"], "actor_id": actor_id},
        ).scalar_one()

    with review_engine.connect() as connection:
        assert connection.execute(
            sa.text(
                """
                SELECT COUNT(*) FROM dbo.REVIEW_REPORT_ESCALATIONS
                WHERE report_id = :report_id
                """
            ),
            {"report_id": legacy["report_id"]},
        ).scalar_one() == 2
        inserted = connection.execute(
            sa.text(
                """
                SELECT actor_user_id, reason, created_at, is_legacy
                FROM dbo.REVIEW_REPORT_ESCALATIONS
                WHERE escalation_id = :event_id
                """
            ),
            {"event_id": new_event_id},
        ).mappings().one()
        assert inserted["actor_user_id"] == actor_id
        assert inserted["reason"] == "New escalation event"
        assert inserted["created_at"] is not None
        assert inserted["is_legacy"] is False

    invalid_inserts = (
        """
        INSERT INTO dbo.REVIEW_REPORT_ESCALATIONS
            (report_id, actor_user_id, reason, created_at)
        VALUES (:report_id, NULL, N'Missing actor', SYSUTCDATETIME())
        """,
        """
        INSERT INTO dbo.REVIEW_REPORT_ESCALATIONS
            (report_id, actor_user_id, reason, created_at)
        VALUES (:report_id, :actor_id, N'Missing timestamp', NULL)
        """,
        """
        INSERT INTO dbo.REVIEW_REPORT_ESCALATIONS
            (report_id, actor_user_id, reason, created_at)
        VALUES (-1, :actor_id, N'Invalid report FK', SYSUTCDATETIME())
        """,
    )
    for statement in invalid_inserts:
        with pytest.raises(sa.exc.DBAPIError):
            with review_engine.begin() as connection:
                connection.execute(
                    sa.text(statement),
                    {"report_id": legacy["report_id"], "actor_id": actor_id},
                )

    for statement in (
        """
        UPDATE dbo.REVIEW_REPORT_ESCALATIONS
        SET reason = N'Attempted rewrite'
        WHERE escalation_id = :event_id
        """,
        """
        DELETE FROM dbo.REVIEW_REPORT_ESCALATIONS
        WHERE escalation_id = :event_id
        """,
    ):
        with pytest.raises(sa.exc.DBAPIError):
            with review_engine.begin() as connection:
                connection.execute(sa.text(statement), {"event_id": new_event_id})

    with review_engine.connect() as connection:
        assert connection.execute(
            sa.text(
                """
                SELECT reason FROM dbo.REVIEW_REPORT_ESCALATIONS
                WHERE escalation_id = :event_id
                """
            ),
            {"event_id": new_event_id},
        ).scalar_one() == "New escalation event"


def test_sqlserver_review_moderation_action_triggers_block_update_and_delete(
    review_engine: sa.Engine,
):
    legacy = _legacy_report(review_engine)
    with review_engine.begin() as connection:
        action_id = connection.execute(
            sa.text(
                """
                INSERT INTO dbo.REVIEW_MODERATION_ACTIONS
                    (review_id, report_id, administrator_id, action_type, reason)
                OUTPUT INSERTED.moderation_action_id
                VALUES (:review_id, :report_id, :actor_id, 'Hide', N'Phase 2A trigger test')
                """
            ),
            {
                "review_id": legacy["review_id"],
                "report_id": legacy["report_id"],
                "actor_id": legacy["reporter_user_id"],
            },
        ).scalar_one()

    for statement in (
        """
        UPDATE dbo.REVIEW_MODERATION_ACTIONS
        SET reason = N'Attempted rewrite'
        WHERE moderation_action_id = :action_id
        """,
        """
        DELETE FROM dbo.REVIEW_MODERATION_ACTIONS
        WHERE moderation_action_id = :action_id
        """,
    ):
        with pytest.raises(sa.exc.DBAPIError):
            with review_engine.begin() as connection:
                connection.execute(sa.text(statement), {"action_id": action_id})

    with review_engine.connect() as connection:
        assert connection.execute(
            sa.text(
                """
                SELECT reason FROM dbo.REVIEW_MODERATION_ACTIONS
                WHERE moderation_action_id = :action_id
                """
            ),
            {"action_id": action_id},
        ).scalar_one() == "Phase 2A trigger test"


def test_dwh_scd2_migration_backfills_and_enforces_current_version_index(
    dwh_engine: sa.Engine,
):
    with dwh_engine.connect() as connection:
        row = connection.execute(
            sa.text(
                """
                SELECT product_id, source_updated_at, effective_from,
                       effective_to, is_current
                FROM dbo.dim_product
                WHERE product_id = 90001
                """
            )
        ).mappings().one()
        assert row["source_updated_at"].isoformat().startswith("2026-01-02T03:04:05")
        assert row["effective_from"] == row["source_updated_at"]
        assert row["effective_to"] is None
        assert row["is_current"] is True
        index = connection.execute(
            sa.text(
                """
                SELECT is_unique, has_filter, filter_definition
                FROM sys.indexes
                WHERE object_id = OBJECT_ID(N'dbo.dim_product')
                  AND name = N'UX_dim_product_current'
                """
            )
        ).mappings().one()
        assert index["is_unique"] is True
        assert index["has_filter"] is True
        assert "is_current" in index["filter_definition"]

    with dwh_engine.begin() as connection:
        connection.execute(
            sa.text(
                """
                INSERT INTO dbo.dim_product (
                    product_id, category_id, category_name, title, condition,
                    list_price, current_status, listed_at, source_updated_at,
                    effective_from, effective_to, is_current, etl_loaded_at
                )
                VALUES (
                    90001, 1, N'Khác', N'Historical version', 'Good',
                    100, 'Available', '2026-01-02T03:04:05',
                    '2026-01-04T03:04:05', '2026-01-04T03:04:05',
                    '2026-01-05T03:04:05', 0, '2026-01-05T03:04:05'
                )
                """
            )
        )

    with pytest.raises(sa.exc.DBAPIError):
        with dwh_engine.begin() as connection:
            connection.execute(
                sa.text(
                    """
                    INSERT INTO dbo.dim_product (
                        product_id, category_id, category_name, title, condition,
                        list_price, current_status, listed_at, source_updated_at,
                        effective_from, effective_to, is_current, etl_loaded_at
                    )
                    VALUES (
                        90001, 1, N'Khác', N'Duplicate current', 'Good',
                        100, 'Available', '2026-01-02T03:04:05',
                        '2026-01-06T03:04:05', '2026-01-06T03:04:05',
                        NULL, 1, '2026-01-06T03:04:05'
                    )
                    """
                )
            )


def test_identity_security_migration_adds_shared_state_and_preserves_legacy_users(
    review_engine: sa.Engine,
):
    with review_engine.connect() as connection:
        legacy = connection.execute(
            sa.text(
                """
                SELECT email_verified_at, pending_email, session_version
                FROM dbo.USERS
                WHERE student_id = '29999999'
                """
            )
        ).mappings().one()
        assert legacy["email_verified_at"] is None
        assert legacy["pending_email"] is None
        assert legacy["session_version"] == 0

        tables = connection.execute(
            sa.text(
                """
                SELECT name FROM sys.tables
                WHERE name IN ('EMAIL_VERIFICATION_TOKENS', 'RATE_LIMIT_BUCKETS')
                """
            )
        ).scalars().all()
        assert set(tables) == {"EMAIL_VERIFICATION_TOKENS", "RATE_LIMIT_BUCKETS"}


def test_phase3_migration_adds_append_only_release_and_product_media(
    review_engine: sa.Engine,
):
    with review_engine.connect() as connection:
        tables = connection.execute(
            sa.text(
                """
                SELECT name FROM sys.tables
                WHERE name IN ('REVIEW_REPORT_RELEASES', 'PRODUCT_MEDIA')
                """
            )
        ).scalars().all()
        assert set(tables) == {"REVIEW_REPORT_RELEASES", "PRODUCT_MEDIA"}

        triggers = connection.execute(
            sa.text(
                """
                SELECT name FROM sys.triggers
                WHERE name IN (
                    'TR_ReviewReportReleases_BlockUpdate',
                    'TR_ReviewReportReleases_BlockDelete'
                )
                """
            )
        ).scalars().all()
        assert set(triggers) == {
            "TR_ReviewReportReleases_BlockUpdate",
            "TR_ReviewReportReleases_BlockDelete",
        }

        indexes = connection.execute(
            sa.text(
                """
                SELECT name FROM sys.indexes
                WHERE object_id = OBJECT_ID(N'dbo.PRODUCT_MEDIA')
                  AND name IN (
                    'UX_ProductMedia_ProductSortActive',
                    'UX_ProductMedia_ProductCoverActive'
                  )
                """
            )
        ).scalars().all()
        assert set(indexes) == {
            "UX_ProductMedia_ProductSortActive",
            "UX_ProductMedia_ProductCoverActive",
        }
