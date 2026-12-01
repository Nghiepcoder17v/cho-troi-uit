import os
import sqlite3
from datetime import datetime
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["JWT_SECRET"] = "test-secret-key-for-pytest-only-1234567890"

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import models
from database import Base


@pytest.fixture()
def isolated_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _required_entities(session: Session):
    category = models.Category(category_name="Moderation Test")
    reporter = models.User(
        student_id="25522001",
        email="25522001@gm.uit.edu.vn",
        password_hash="test",
        full_name="Reporter",
    )
    reviewer = models.User(
        student_id="25522002",
        email="25522002@gm.uit.edu.vn",
        password_hash="test",
        full_name="Reviewer",
    )
    seller = models.User(
        student_id="25522003",
        email="25522003@gm.uit.edu.vn",
        password_hash="test",
        full_name="Seller",
    )
    session.add_all([category, reporter, reviewer, seller])
    session.flush()

    product = models.Product(
        seller_id=seller.user_id,
        category_id=category.category_id,
        title="Review moderation test",
        price=45000,
        condition="Good",
        status="Sold",
    )
    session.add(product)
    session.flush()

    transaction = models.Transaction(
        product_id=product.product_id,
        buyer_id=reviewer.user_id,
        amount=45000,
        status="Completed",
        transaction_date=datetime(2026, 11, 20),
    )
    session.add(transaction)
    session.flush()

    review = models.Review(
        transaction_id=transaction.transaction_id,
        reviewer_id=reviewer.user_id,
        reviewee_id=seller.user_id,
        rating=5,
    )
    session.add(review)
    session.flush()
    return reporter, reviewer, seller, review


def _add_report(
    session: Session,
    *,
    reporter: models.User,
    review: models.Review,
    status: str = "Submitted",
):
    report = models.ReviewReport(
        review_id=review.review_id,
        reporter_user_id=reporter.user_id,
        reason_code="OTHER",
        description="Schema test",
        status=status,
    )
    session.add(report)
    session.flush()
    return report


def test_moderation_tables_exist_in_isolated_metadata(isolated_session):
    table_names = set(Base.metadata.tables)
    assert {
        "review_reports",
        "review_moderation",
        "review_moderation_actions",
        "review_report_escalations",
    } <= table_names


def test_review_report_foreign_keys_are_correct(isolated_session):
    table = Base.metadata.tables["review_reports"]
    foreign_keys = {
        (column.name, foreign_key.column.table.name, foreign_key.column.name)
        for column in table.c
        for foreign_key in column.foreign_keys
    }
    assert ("review_id", "reviews", "review_id") in foreign_keys
    assert ("reporter_user_id", "users", "user_id") in foreign_keys
    assert ("assigned_moderator_user_id", "users", "user_id") in foreign_keys


def test_review_moderation_is_one_to_one(isolated_session):
    table = Base.metadata.tables["review_moderation"]
    assert table.c.review_id.primary_key
    foreign_key = next(iter(table.c.review_id.foreign_keys))
    assert foreign_key.column.table.name == "reviews"
    assert foreign_key.column.name == "review_id"


def test_review_moderation_action_supports_nullable_report(isolated_session):
    table = Base.metadata.tables["review_moderation_actions"]
    assert table.c.report_id.nullable
    foreign_key = next(iter(table.c.report_id.foreign_keys))
    assert foreign_key.column.table.name == "review_reports"
    assert foreign_key.column.name == "report_id"


def test_invalid_report_status_is_rejected(isolated_session):
    reporter, _, _, review = _required_entities(isolated_session)
    report = models.ReviewReport(
        review_id=review.review_id,
        reporter_user_id=reporter.user_id,
        reason_code="OTHER",
        status="Unknown",
    )
    isolated_session.add(report)
    with pytest.raises(IntegrityError):
        isolated_session.commit()


def test_invalid_moderation_status_is_rejected(isolated_session):
    _, _, administrator, review = _required_entities(isolated_session)
    isolated_session.add(
        models.ReviewModeration(
            review_id=review.review_id,
            status="Unknown",
            updated_by_user_id=administrator.user_id,
            reason="Invalid state test",
        )
    )
    with pytest.raises(IntegrityError):
        isolated_session.commit()


def test_invalid_action_type_is_rejected(isolated_session):
    _, _, administrator, review = _required_entities(isolated_session)
    isolated_session.add(
        models.ReviewModerationAction(
            review_id=review.review_id,
            report_id=None,
            administrator_id=administrator.user_id,
            action_type="Delete",
            reason="Invalid action test",
        )
    )
    with pytest.raises(IntegrityError):
        isolated_session.commit()


def test_duplicate_active_report_is_rejected(isolated_session):
    reporter, _, _, review = _required_entities(isolated_session)
    _add_report(isolated_session, reporter=reporter, review=review)
    isolated_session.commit()
    isolated_session.add(
        models.ReviewReport(
            review_id=review.review_id,
            reporter_user_id=reporter.user_id,
            reason_code="OTHER",
            status="InReview",
        )
    )
    with pytest.raises(IntegrityError):
        isolated_session.commit()


def test_different_reporters_can_report_same_review(isolated_session):
    reporter, _, _, review = _required_entities(isolated_session)
    other_reporter = models.User(
        student_id="25522004",
        email="25522004@gm.uit.edu.vn",
        password_hash="test",
        full_name="Other Reporter",
    )
    isolated_session.add(other_reporter)
    isolated_session.flush()
    _add_report(isolated_session, reporter=reporter, review=review)
    _add_report(isolated_session, reporter=other_reporter, review=review)
    isolated_session.commit()
    assert isolated_session.query(models.ReviewReport).count() == 2


@pytest.mark.parametrize("terminal_status", ["Dismissed", "Actioned"])
def test_reporter_can_report_again_after_terminal_status(
    isolated_session, terminal_status
):
    reporter, _, _, review = _required_entities(isolated_session)
    _add_report(
        isolated_session,
        reporter=reporter,
        review=review,
        status=terminal_status,
    )
    isolated_session.commit()
    _add_report(
        isolated_session,
        reporter=reporter,
        review=review,
        status="Submitted",
    )
    isolated_session.commit()
    assert isolated_session.query(models.ReviewReport).count() == 2


def test_existing_review_is_visible_by_default(isolated_session):
    _, _, _, review = _required_entities(isolated_session)
    isolated_session.commit()
    assert (
        isolated_session.get(models.ReviewModeration, review.review_id)
        is None
    )


def test_hide_restore_actions_are_append_only(isolated_session):
    _, _, administrator, review = _required_entities(isolated_session)
    moderation = models.ReviewModeration(
        review_id=review.review_id,
        status="Hidden",
        updated_by_user_id=administrator.user_id,
        reason="Hide review",
    )
    isolated_session.add(moderation)
    isolated_session.flush()
    isolated_session.add(
        models.ReviewModerationAction(
            review_id=review.review_id,
            report_id=None,
            administrator_id=administrator.user_id,
            action_type="Hide",
            reason="Hide review",
        )
    )
    isolated_session.flush()

    moderation.status = "Visible"
    moderation.reason = "Restore review"
    moderation.updated_by_user_id = administrator.user_id
    isolated_session.add(
        models.ReviewModerationAction(
            review_id=review.review_id,
            report_id=None,
            administrator_id=administrator.user_id,
            action_type="Restore",
            reason="Restore review",
        )
    )
    isolated_session.commit()

    actions = (
        isolated_session.query(models.ReviewModerationAction)
        .filter_by(review_id=review.review_id)
        .order_by(models.ReviewModerationAction.moderation_action_id)
        .all()
    )
    assert [action.action_type for action in actions] == ["Hide", "Restore"]


def _second_review(session: Session, reviewer: models.User, seller: models.User):
    category = session.query(models.Category).filter_by(
        category_name="Moderation Test"
    ).one()
    product = models.Product(
        seller_id=seller.user_id,
        category_id=category.category_id,
        title="Second moderation test",
        price=45000,
        condition="Good",
        status="Sold",
    )
    session.add(product)
    session.flush()
    transaction = models.Transaction(
        product_id=product.product_id,
        buyer_id=reviewer.user_id,
        amount=45000,
        status="Completed",
        transaction_date=datetime(2026, 11, 20),
    )
    session.add(transaction)
    session.flush()
    review = models.Review(
        transaction_id=transaction.transaction_id,
        reviewer_id=reviewer.user_id,
        reviewee_id=seller.user_id,
        rating=4,
    )
    session.add(review)
    session.flush()
    return review


def test_cross_record_action_report_mismatch_is_rejected(isolated_session):
    reporter, reviewer, seller, review_a = _required_entities(isolated_session)
    review_b = _second_review(isolated_session, reviewer, seller)
    report_a = _add_report(
        isolated_session,
        reporter=reporter,
        review=review_a,
    )
    isolated_session.commit()

    isolated_session.add(
        models.ReviewModerationAction(
            review_id=review_b.review_id,
            report_id=report_a.report_id,
            administrator_id=seller.user_id,
            action_type="Hide",
            reason="Cross-record mismatch",
        )
    )
    with pytest.raises(IntegrityError):
        isolated_session.commit()


def test_matching_action_report_pair_succeeds(isolated_session):
    reporter, _, administrator, review = _required_entities(isolated_session)
    report = _add_report(
        isolated_session,
        reporter=reporter,
        review=review,
    )
    isolated_session.commit()

    action = models.ReviewModerationAction(
        review_id=review.review_id,
        report_id=report.report_id,
        administrator_id=administrator.user_id,
        action_type="Hide",
        reason="Matching report",
    )
    isolated_session.add(action)
    isolated_session.commit()
    assert isolated_session.get(
        models.ReviewModerationAction,
        action.moderation_action_id,
    ) is not None


def test_action_with_null_report_succeeds(isolated_session):
    _, _, administrator, review = _required_entities(isolated_session)
    action = models.ReviewModerationAction(
        review_id=review.review_id,
        report_id=None,
        administrator_id=administrator.user_id,
        action_type="Hide",
        reason="Administrator action",
    )
    isolated_session.add(action)
    isolated_session.commit()
    assert isolated_session.get(
        models.ReviewModerationAction,
        action.moderation_action_id,
    ) is not None


def test_composite_foreign_key_and_parent_unique_exist(isolated_session):
    report_table = Base.metadata.tables["review_reports"]
    action_table = Base.metadata.tables["review_moderation_actions"]

    assert any(
        constraint.name == "UQ_REVIEW_REPORTS_REVIEW_REPORT"
        and [column.name for column in constraint.columns]
        == ["review_id", "report_id"]
        for constraint in report_table.constraints
        if hasattr(constraint, "columns")
    )
    assert any(
        constraint.name == "FK_REVIEW_MOD_ACTION_REVIEW_REPORT"
        and list(constraint.column_keys)
        == ["review_id", "report_id"]
        for constraint in action_table.constraints
        if hasattr(constraint, "column_keys")
    )


def test_audit_update_and_delete_are_rejected(isolated_session):
    _, _, administrator, review = _required_entities(isolated_session)
    isolated_session.add_all(
        [
            models.ReviewModerationAction(
                review_id=review.review_id,
                report_id=None,
                administrator_id=administrator.user_id,
                action_type="Hide",
                reason="Original hide",
            ),
            models.ReviewModerationAction(
                review_id=review.review_id,
                report_id=None,
                administrator_id=administrator.user_id,
                action_type="Restore",
                reason="Original restore",
            ),
        ]
    )
    isolated_session.commit()

    first_action = (
        isolated_session.query(models.ReviewModerationAction)
        .filter_by(action_type="Hide")
        .one()
    )

    with pytest.raises(IntegrityError):
        isolated_session.execute(
            models.ReviewModerationAction.__table__.update()
            .where(
                models.ReviewModerationAction.moderation_action_id
                == first_action.moderation_action_id
            )
            .values(reason="Mutated")
        )
    isolated_session.rollback()

    first_action = isolated_session.get(
        models.ReviewModerationAction,
        first_action.moderation_action_id,
    )
    assert first_action.reason == "Original hide"

    with pytest.raises(IntegrityError):
        isolated_session.execute(
            models.ReviewModerationAction.__table__.delete().where(
                models.ReviewModerationAction.moderation_action_id
                == first_action.moderation_action_id
            )
        )
    isolated_session.rollback()

    remaining = (
        isolated_session.query(models.ReviewModerationAction)
        .filter_by(review_id=review.review_id)
        .order_by(models.ReviewModerationAction.moderation_action_id)
        .all()
    )
    assert [action.action_type for action in remaining] == ["Hide", "Restore"]

    isolated_session.add(
        models.ReviewModerationAction(
            review_id=review.review_id,
            report_id=None,
            administrator_id=administrator.user_id,
            action_type="Hide",
            reason="Allowed new insert",
        )
    )
    isolated_session.commit()
    assert (
        isolated_session.query(models.ReviewModerationAction)
        .filter_by(reason="Allowed new insert")
        .count()
        == 1
    )


def test_escalation_history_supports_new_and_legacy_events(isolated_session):
    reporter, _, moderator, review = _required_entities(isolated_session)
    report = _add_report(isolated_session, reporter=reporter, review=review)

    isolated_session.add_all(
        [
            models.ReviewReportEscalation(
                report_id=report.report_id,
                actor_user_id=moderator.user_id,
                reason="Needs independent review",
                created_at=datetime(2026, 11, 21, 1, 0),
                is_legacy=False,
            ),
            models.ReviewReportEscalation(
                report_id=report.report_id,
                actor_user_id=None,
                reason="Legacy reason",
                created_at=None,
                is_legacy=True,
            ),
        ]
    )
    isolated_session.commit()

    events = (
        isolated_session.query(models.ReviewReportEscalation)
        .filter_by(report_id=report.report_id)
        .order_by(models.ReviewReportEscalation.escalation_id)
        .all()
    )
    assert len(events) == 2
    assert events[0].is_legacy is False
    assert events[0].actor_user_id == moderator.user_id
    assert events[1].is_legacy is True
    assert events[1].actor_user_id is None
    assert events[1].created_at is None


def test_escalation_history_rejects_invalid_identity(isolated_session):
    reporter, _, moderator, review = _required_entities(isolated_session)
    report = _add_report(isolated_session, reporter=reporter, review=review)
    isolated_session.add(
        models.ReviewReportEscalation(
            report_id=report.report_id,
            actor_user_id=moderator.user_id,
            reason="Missing timestamp",
            created_at=None,
            is_legacy=False,
        )
    )
    with pytest.raises(IntegrityError):
        isolated_session.commit()


def test_escalation_history_rejects_update_and_delete(isolated_session):
    reporter, _, moderator, review = _required_entities(isolated_session)
    report = _add_report(isolated_session, reporter=reporter, review=review)
    escalation = models.ReviewReportEscalation(
        report_id=report.report_id,
        actor_user_id=moderator.user_id,
        reason="Original escalation",
        created_at=datetime(2026, 11, 21, 1, 0),
        is_legacy=False,
    )
    isolated_session.add(escalation)
    isolated_session.commit()

    with pytest.raises(IntegrityError):
        isolated_session.execute(
            models.ReviewReportEscalation.__table__.update()
            .where(
                models.ReviewReportEscalation.escalation_id
                == escalation.escalation_id
            )
            .values(reason="Mutated")
        )
    isolated_session.rollback()

    persisted = isolated_session.get(
        models.ReviewReportEscalation,
        escalation.escalation_id,
    )
    assert persisted.reason == "Original escalation"

    with pytest.raises(IntegrityError):
        isolated_session.execute(
            models.ReviewReportEscalation.__table__.delete().where(
                models.ReviewReportEscalation.escalation_id
                == escalation.escalation_id
            )
        )
    isolated_session.rollback()


def test_sqlite_escalation_migration_matches_model_and_backfills_legacy_rows():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(
        """
        CREATE TABLE users (user_id INTEGER PRIMARY KEY);
        CREATE TABLE review_reports (
            report_id INTEGER PRIMARY KEY,
            status VARCHAR(16) NOT NULL,
            resolution_code VARCHAR(32),
            resolution_note VARCHAR(1000),
            resolved_at DATETIME
        );
        INSERT INTO users (user_id) VALUES (10), (11);
        INSERT INTO review_reports (
            report_id, status, resolution_code, resolution_note, resolved_at
        ) VALUES
            (100, 'Escalated', 'Escalated', 'Keep legacy reason', NULL),
            (101, 'Dismissed', 'Dismissed', 'Keep final decision', '2026-11-20');
        """
    )

    migration_path = (
        Path(__file__).resolve().parents[2]
        / "database_scripts"
        / "migrations"
        / "20261121_review_escalation_history.sqlite.sql"
    )
    migration = migration_path.read_text(encoding="utf-8")
    connection.executescript(migration)

    migrated_columns = {
        row["name"]
        for row in connection.execute(
            "PRAGMA table_info(review_report_escalations)"
        )
    }
    model_columns = set(models.ReviewReportEscalation.__table__.columns.keys())
    assert migrated_columns == model_columns

    migrated_indexes = {
        row["name"]
        for row in connection.execute(
            "PRAGMA index_list(review_report_escalations)"
        )
    }
    model_indexes = {
        index.name for index in models.ReviewReportEscalation.__table__.indexes
    }
    assert model_indexes <= migrated_indexes

    legacy_event = connection.execute(
        "SELECT * FROM review_report_escalations WHERE report_id = 100"
    ).fetchone()
    assert legacy_event["actor_user_id"] is None
    assert legacy_event["reason"] == "Keep legacy reason"
    assert legacy_event["created_at"] is None
    assert legacy_event["is_legacy"] == 1
    legacy_report = connection.execute(
        "SELECT resolution_code, resolution_note, resolved_at "
        "FROM review_reports WHERE report_id = 100"
    ).fetchone()
    assert tuple(legacy_report) == (None, None, None)

    unaffected_report = connection.execute(
        "SELECT resolution_code, resolution_note, resolved_at "
        "FROM review_reports WHERE report_id = 101"
    ).fetchone()
    assert tuple(unaffected_report) == (
        "Dismissed",
        "Keep final decision",
        "2026-11-20",
    )
    assert connection.execute(
        "SELECT COUNT(*) FROM review_report_escalations WHERE report_id = 101"
    ).fetchone()[0] == 0

    connection.executescript(migration)
    assert connection.execute(
        "SELECT COUNT(*) FROM review_report_escalations WHERE report_id = 100"
    ).fetchone()[0] == 1
    connection.close()
