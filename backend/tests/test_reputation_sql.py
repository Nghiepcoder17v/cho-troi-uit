import os
from datetime import datetime

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["JWT_SECRET"] = "test-secret-key-for-pytest-only-1234567890"

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import models
import schemas
from database import Base
from main import (
    _compute_reputation,
    _review_history,
    _transaction_history,
    get_public_profile,
    get_review_moderation_detail,
    hide_review,
    restore_review,
)


@pytest.fixture()
def isolated_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _parties(session: Session):
    category = models.Category(category_name="Test")
    buyer = models.User(
        student_id="25521001",
        email="25521001@gm.uit.edu.vn",
        password_hash="test",
        full_name="Buyer",
    )
    seller = models.User(
        student_id="25521002",
        email="25521002@gm.uit.edu.vn",
        password_hash="test",
        full_name="Seller",
    )
    third_party = models.User(
        student_id="25521003",
        email="25521003@gm.uit.edu.vn",
        password_hash="test",
        full_name="Third Party",
    )
    session.add_all([category, buyer, seller, third_party])
    session.flush()
    return category, buyer, seller, third_party


def _completed_transaction(
    session: Session,
    *,
    category: models.Category,
    buyer: models.User,
    seller: models.User,
    events: list[tuple[str, int | None]],
):
    product = models.Product(
        seller_id=seller.user_id,
        category_id=category.category_id,
        title="Reputation product",
        price=45000,
        condition="Good",
        status="Sold",
    )
    session.add(product)
    session.flush()
    transaction = models.Transaction(
        product_id=product.product_id,
        buyer_id=buyer.user_id,
        amount=45000,
        status="Completed",
        transaction_date=datetime(2026, 11, 20),
    )
    session.add(transaction)
    session.flush()
    for event_type, actor_user_id in events:
        session.add(
            models.TransactionEvent(
                transaction_id=transaction.transaction_id,
                actor_user_id=actor_user_id,
                event_type=event_type,
                from_status="Accepted",
                to_status="Completed",
            )
        )
    session.flush()
    return transaction, product


def test_valid_buyer_to_seller_review_contributes(isolated_session):
    category, buyer, seller, _ = _parties(isolated_session)
    transaction, _ = _completed_transaction(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        events=[("SELLER_ACCEPTED", seller.user_id)],
    )
    isolated_session.add(
        models.Review(
            transaction_id=transaction.transaction_id,
            reviewer_id=buyer.user_id,
            reviewee_id=seller.user_id,
            rating=5,
        )
    )
    isolated_session.commit()

    reputation = _compute_reputation(isolated_session, seller.user_id)
    assert reputation["score"] == 5.0
    assert reputation["review_count"] == 1
    assert reputation["rating_distribution"] == {
        "1": 0,
        "2": 0,
        "3": 0,
        "4": 0,
        "5": 1,
    }


def test_seller_to_buyer_and_third_party_reviews_are_excluded(isolated_session):
    category, buyer, seller, third_party = _parties(isolated_session)
    transaction, _ = _completed_transaction(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        events=[("SELLER_ACCEPTED", seller.user_id)],
    )
    isolated_session.add_all(
        [
            models.Review(
                transaction_id=transaction.transaction_id,
                reviewer_id=seller.user_id,
                reviewee_id=buyer.user_id,
                rating=5,
            ),
            models.Review(
                transaction_id=transaction.transaction_id,
                reviewer_id=third_party.user_id,
                reviewee_id=seller.user_id,
                rating=1,
            ),
        ]
    )
    isolated_session.commit()

    reputation = _compute_reputation(isolated_session, seller.user_id)
    assert reputation["score"] is None
    assert reputation["review_count"] == 0
    assert reputation["rating_distribution"] == {
        "1": 0,
        "2": 0,
        "3": 0,
        "4": 0,
        "5": 0,
    }


@pytest.mark.parametrize(
    "events",
    [
        [],
        [("SELLER_CONFIRMED", 25521002)],
        [("SELLER_ACCEPTED", None)],
        [("SELLER_ACCEPTED", 25521002), ("SELLER_CONFIRMED", 25521003)],
    ],
)
def test_invalid_historical_seller_evidence_is_excluded(isolated_session, events):
    category, buyer, seller, _ = _parties(isolated_session)
    transaction, _ = _completed_transaction(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        events=[],
    )
    for event_type, actor_id in events:
        if actor_id == 25521002:
            actor_id = seller.user_id
        elif actor_id == 25521003:
            actor_id = buyer.user_id
        isolated_session.add(
            models.TransactionEvent(
                transaction_id=transaction.transaction_id,
                actor_user_id=actor_id,
                event_type=event_type,
                from_status="Accepted",
                to_status="Completed",
            )
        )
    isolated_session.add(
        models.Review(
            transaction_id=transaction.transaction_id,
            reviewer_id=buyer.user_id,
            reviewee_id=seller.user_id,
            rating=4,
        )
    )
    isolated_session.commit()

    reputation = _compute_reputation(isolated_session, seller.user_id)
    assert reputation["score"] is None
    assert reputation["review_count"] == 0


def test_historical_seller_is_rated_after_owner_change(isolated_session):
    category, buyer, seller, replacement = _parties(isolated_session)
    transaction, product = _completed_transaction(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        events=[("SELLER_ACCEPTED", None)],
    )
    isolated_session.add(
        models.Review(
            transaction_id=transaction.transaction_id,
            reviewer_id=buyer.user_id,
            reviewee_id=seller.user_id,
            rating=4,
        )
    )
    isolated_session.flush()
    isolated_session.query(models.TransactionEvent).filter_by(
        transaction_id=transaction.transaction_id
    ).delete()
    isolated_session.add(
        models.TransactionEvent(
            transaction_id=transaction.transaction_id,
            actor_user_id=seller.user_id,
            event_type="SELLER_ACCEPTED",
            from_status="Pending",
            to_status="Accepted",
        )
    )
    product.seller_id = replacement.user_id
    isolated_session.commit()

    seller_reputation = _compute_reputation(isolated_session, seller.user_id)
    replacement_reputation = _compute_reputation(isolated_session, replacement.user_id)
    assert seller_reputation["score"] == 4.0
    assert seller_reputation["review_count"] == 1
    assert replacement_reputation["score"] is None
    assert replacement_reputation["review_count"] == 0


def test_mean_rounding_distribution_and_no_duplicate_inflation(isolated_session):
    category, buyer, seller, third_party = _parties(isolated_session)
    transaction_one, _ = _completed_transaction(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        events=[("SELLER_ACCEPTED", seller.user_id)],
    )
    isolated_session.add(
        models.Review(
            transaction_id=transaction_one.transaction_id,
            reviewer_id=buyer.user_id,
            reviewee_id=seller.user_id,
            rating=4,
        )
    )
    isolated_session.flush()

    buyer_two = models.User(
        student_id="25521004",
        email="25521004@gm.uit.edu.vn",
        password_hash="test",
        full_name="Buyer Two",
    )
    isolated_session.add(buyer_two)
    isolated_session.flush()
    transaction_two, _ = _completed_transaction(
        isolated_session,
        category=category,
        buyer=buyer_two,
        seller=seller,
        events=[("SELLER_ACCEPTED", seller.user_id)],
    )
    isolated_session.add(
        models.Review(
            transaction_id=transaction_two.transaction_id,
            reviewer_id=buyer_two.user_id,
            reviewee_id=seller.user_id,
            rating=5,
        )
    )
    isolated_session.commit()

    reputation = _compute_reputation(isolated_session, seller.user_id)
    assert reputation["score"] == 4.5
    assert reputation["review_count"] == 2
    assert reputation["rating_distribution"] == {
        "1": 0,
        "2": 0,
        "3": 0,
        "4": 1,
        "5": 1,
    }


def test_two_way_review_history_is_deduplicated_and_directional(isolated_session):
    category, buyer, seller, third_party = _parties(isolated_session)
    transaction, _ = _completed_transaction(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        events=[("SELLER_ACCEPTED", seller.user_id)],
    )
    isolated_session.add_all(
        [
            models.Review(
                transaction_id=transaction.transaction_id,
                reviewer_id=buyer.user_id,
                reviewee_id=seller.user_id,
                rating=5,
            ),
            models.Review(
                transaction_id=transaction.transaction_id,
                reviewer_id=seller.user_id,
                reviewee_id=buyer.user_id,
                rating=4,
            ),
        ]
    )
    isolated_session.commit()

    seller_history = _review_history(isolated_session, seller.user_id)
    buyer_history = _review_history(isolated_session, buyer.user_id)

    assert len(seller_history) == 2
    assert len(buyer_history) == 2
    assert {item["direction"] for item in seller_history} == {"received", "sent"}
    assert {item["direction"] for item in buyer_history} == {"received", "sent"}
    assert all("reviewer_id" in item and "reviewee_id" in item for item in seller_history)
    assert all("counterparty" in item and "product_title" in item for item in seller_history)


def test_review_model_exposes_no_moderation_exclusion_state():
    assert not hasattr(models.Review, "moderated")
    assert not hasattr(models.Review, "is_hidden")
    assert not hasattr(models.Review, "exclusion")


def _add_review(
    session: Session,
    *,
    category: models.Category,
    buyer: models.User,
    seller: models.User,
    rating: int,
    events: list[tuple[str, int | None]] | None = None,
    reviewer: models.User | None = None,
):
    transaction, product = _completed_transaction(
        session,
        category=category,
        buyer=buyer,
        seller=seller,
        events=events or [("SELLER_ACCEPTED", seller.user_id)],
    )
    review = models.Review(
        transaction_id=transaction.transaction_id,
        reviewer_id=(reviewer or buyer).user_id,
        reviewee_id=seller.user_id,
        rating=rating,
        comment=f"rating-{rating}",
    )
    session.add(review)
    session.flush()
    return review, transaction, product


def test_public_history_visibility_handles_legacy_visible_hidden_and_open_reports(
    isolated_session,
):
    category, buyer, seller, reporter = _parties(isolated_session)
    legacy_review, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=5,
    )
    visible_review, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=4,
    )
    hidden_review, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=1,
    )
    reported_review_ids = []
    for status in ("Submitted", "InReview", "Escalated"):
        review, _, _ = _add_review(
            isolated_session,
            category=category,
            buyer=buyer,
            seller=seller,
            rating=3,
        )
        reported_review_ids.append(review.review_id)
        isolated_session.add(
            models.ReviewReport(
                review_id=review.review_id,
                reporter_user_id=reporter.user_id,
                reason_code="OTHER",
                status=status,
            )
        )

    isolated_session.add(
        models.ReviewModeration(
            review_id=visible_review.review_id,
            status="Visible",
            updated_by_user_id=seller.user_id,
            reason="Explicitly visible",
        )
    )
    isolated_session.add(
        models.ReviewModeration(
            review_id=hidden_review.review_id,
            status="Hidden",
            updated_by_user_id=seller.user_id,
            reason="Admin hidden",
        )
    )
    isolated_session.commit()

    history = _review_history(isolated_session, seller.user_id)
    history_ids = {item["review_id"] for item in history}
    assert legacy_review.review_id in history_ids
    assert visible_review.review_id in history_ids
    assert hidden_review.review_id not in history_ids
    assert set(reported_review_ids) <= history_ids
    assert all(
        not {"moderation", "moderation_status", "reports", "actions"} & item.keys()
        for item in history
    )
    buyer_transactions = _transaction_history(
        isolated_session,
        buyer.user_id,
        buyer=True,
    )
    hidden_transaction = next(
        item
        for item in buyer_transactions
        if item["transaction_id"] == isolated_session.get(
            models.Review, hidden_review.review_id
        ).transaction_id
    )
    assert hidden_transaction["my_review"] is None


def test_reputation_excludes_hidden_reviews_but_preserves_eligibility_and_sales(
    isolated_session,
):
    category, buyer, seller, third_party = _parties(isolated_session)
    legacy_visible, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=5,
    )
    explicit_visible, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=3,
    )
    hidden_eligible, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=1,
    )
    hidden_ineligible, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=2,
        reviewer=third_party,
    )
    isolated_session.add_all(
        [
            models.ReviewModeration(
                review_id=explicit_visible.review_id,
                status="Visible",
                updated_by_user_id=seller.user_id,
                reason="Explicitly visible",
            ),
            models.ReviewModeration(
                review_id=hidden_eligible.review_id,
                status="Hidden",
                updated_by_user_id=seller.user_id,
                reason="Hidden eligible review",
            ),
            models.ReviewModeration(
                review_id=hidden_ineligible.review_id,
                status="Hidden",
                updated_by_user_id=seller.user_id,
                reason="Hidden ineligible review",
            ),
        ]
    )
    isolated_session.commit()

    reputation = _compute_reputation(isolated_session, seller.user_id)
    assert reputation["score"] == 4.0
    assert reputation["review_count"] == 2
    assert reputation["rating_distribution"] == {
        "1": 0,
        "2": 0,
        "3": 1,
        "4": 0,
        "5": 1,
    }
    assert reputation["total_sales"] == 4
    assert reputation["completed_sales"] == 4
    assert legacy_visible.review_id not in {
        hidden_eligible.review_id,
        hidden_ineligible.review_id,
    }


def test_hidden_reviews_leave_zero_reputation_without_changing_sales(isolated_session):
    category, buyer, seller, _ = _parties(isolated_session)
    review, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=2,
    )
    isolated_session.add(
        models.ReviewModeration(
            review_id=review.review_id,
            status="Hidden",
            updated_by_user_id=seller.user_id,
            reason="Hidden",
        )
    )
    isolated_session.commit()

    reputation = _compute_reputation(isolated_session, seller.user_id)
    assert reputation["score"] is None
    assert reputation["review_count"] == 0
    assert reputation["rating_distribution"] == {
        "1": 0,
        "2": 0,
        "3": 0,
        "4": 0,
        "5": 0,
    }
    assert reputation["total_sales"] == 1
    assert reputation["completed_sales"] == 1


def test_restore_reintroduces_public_review_and_reputation_without_erasing_audit(
    isolated_session,
):
    category, buyer, seller, _ = _parties(isolated_session)
    review, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=4,
    )
    hidden = hide_review(
        review.review_id,
        schemas.ReviewModerationRequest(reason="Hide reason"),
        db=isolated_session,
        current_admin=seller,
    )
    assert hidden["status"] == "success"
    hide_action = (
        isolated_session.query(models.ReviewModerationAction)
        .filter_by(review_id=review.review_id, action_type="Hide")
        .one()
    )
    hide_action_id = hide_action.moderation_action_id

    assert _review_history(isolated_session, seller.user_id) == []
    assert _compute_reputation(isolated_session, seller.user_id)["review_count"] == 0

    result = restore_review(
        review.review_id,
        schemas.ReviewRestoreRequest(reason="Restore reason"),
        db=isolated_session,
        current_admin=seller,
    )
    assert result["status"] == "success"
    assert [item["review_id"] for item in _review_history(isolated_session, seller.user_id)] == [
        review.review_id
    ]
    reputation = _compute_reputation(isolated_session, seller.user_id)
    assert reputation["score"] == 4.0
    assert reputation["review_count"] == 1
    assert reputation["rating_distribution"]["4"] == 1

    actions = (
        isolated_session.query(models.ReviewModerationAction)
        .filter_by(review_id=review.review_id)
        .order_by(models.ReviewModerationAction.moderation_action_id)
        .all()
    )
    assert [action.action_type for action in actions] == ["Hide", "Restore"]
    assert actions[0].moderation_action_id == hide_action_id
    assert actions[0].reason == "Hide reason"


def test_public_profile_excludes_hidden_review_and_admin_detail_keeps_it(
    isolated_session,
):
    category, buyer, seller, _ = _parties(isolated_session)
    review, _, _ = _add_review(
        isolated_session,
        category=category,
        buyer=buyer,
        seller=seller,
        rating=1,
    )
    isolated_session.add(
        models.ReviewModeration(
            review_id=review.review_id,
            status="Hidden",
            updated_by_user_id=seller.user_id,
            reason="Private moderation reason",
        )
    )
    isolated_session.commit()

    profile = get_public_profile(seller.user_id, db=isolated_session)
    assert profile["data"]["review_count"] == 0
    assert "moderation" not in profile["data"]
    assert "reports" not in profile["data"]
    assert "comment" not in profile["data"]

    admin_detail = get_review_moderation_detail(
        review.review_id,
        db=isolated_session,
        current_admin=seller,
    )
    assert admin_detail["data"]["review"]["review_id"] == review.review_id
    assert admin_detail["data"]["review"]["comment"] == "rating-1"
    assert admin_detail["data"]["moderation"]["status"] == "Hidden"
