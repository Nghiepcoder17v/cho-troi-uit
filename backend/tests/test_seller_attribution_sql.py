import os
from datetime import datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["JWT_SECRET"] = "test-secret-key-for-pytest-only-1234567890"

import models
import schemas
from database import Base
from main import _historical_seller_expression, _transaction_history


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
        student_id="25520001",
        email="25520001@gm.uit.edu.vn",
        password_hash="test",
        full_name="Buyer",
    )
    seller_a = models.User(
        student_id="25520002",
        email="25520002@gm.uit.edu.vn",
        password_hash="test",
        full_name="Seller A",
    )
    seller_b = models.User(
        student_id="25520003",
        email="25520003@gm.uit.edu.vn",
        password_hash="test",
        full_name="Seller B",
    )
    session.add_all([category, buyer, seller_a, seller_b])
    session.flush()
    return category, buyer, seller_a, seller_b


def _transaction(
    session: Session,
    category: models.Category,
    buyer: models.User,
    seller: models.User,
    *,
    status: str,
    product_status: str,
    events: list[tuple[str, int | None]],
):
    product = models.Product(
        seller_id=seller.user_id,
        category_id=category.category_id,
        title="Test product",
        price=45000,
        condition="Good",
        status=product_status,
    )
    session.add(product)
    session.flush()
    transaction = models.Transaction(
        product_id=product.product_id,
        buyer_id=buyer.user_id,
        amount=45000,
        status=status,
        transaction_date=datetime(2026, 11, 18),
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
                to_status=status,
            )
        )
    session.flush()
    return transaction, product


def _attributed_seller_id(session: Session, transaction_id: int):
    statement = (
        select(_historical_seller_expression())
        .select_from(models.Transaction)
        .join(models.Product, models.Transaction.product_id == models.Product.product_id)
        .where(models.Transaction.transaction_id == transaction_id)
    )
    return session.scalar(statement)


def test_null_seller_confirmed_actor_fails_closed_in_sql(isolated_session):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Accepted",
        product_status="Reserved",
        events=[
            ("SELLER_ACCEPTED", seller_a.user_id),
            ("SELLER_CONFIRMED", None),
        ],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) is None


def test_null_seller_cancelled_actor_fails_closed_in_sql(isolated_session):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Cancelled",
        product_status="Available",
        events=[
            ("SELLER_ACCEPTED", seller_a.user_id),
            ("SELLER_CANCELLED", None),
        ],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) is None


def test_null_seller_rejected_actor_fails_closed_in_sql(isolated_session):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Cancelled",
        product_status="Available",
        events=[
            ("SELLER_ACCEPTED", seller_a.user_id),
            ("SELLER_REJECTED", None),
        ],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) is None


def test_null_system_completion_actor_does_not_invalidate_seller_in_sql(isolated_session):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Completed",
        product_status="Sold",
        events=[
            ("SELLER_ACCEPTED", seller_a.user_id),
            ("TRANSACTION_COMPLETED", None),
        ],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) == seller_a.user_id


def test_same_seller_actor_remains_valid_in_sql(isolated_session):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Accepted",
        product_status="Reserved",
        events=[
            ("SELLER_ACCEPTED", seller_a.user_id),
            ("SELLER_CONFIRMED", seller_a.user_id),
        ],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) == seller_a.user_id


def test_different_seller_actors_fail_closed_in_sql(isolated_session):
    category, buyer, seller_a, seller_b = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Accepted",
        product_status="Reserved",
        events=[
            ("SELLER_ACCEPTED", seller_a.user_id),
            ("SELLER_CONFIRMED", seller_b.user_id),
        ],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) is None


def test_pending_reserved_does_not_fallback_after_malformed_seller_event_in_sql(
    isolated_session,
):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Pending",
        product_status="Reserved",
        events=[("SELLER_CONFIRMED", None)],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) is None


def test_pending_reserved_without_seller_events_uses_current_owner_in_sql(isolated_session):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Pending",
        product_status="Reserved",
        events=[],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) == seller_a.user_id


def test_legacy_completed_without_seller_events_is_unattributed_in_sql(isolated_session):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Completed",
        product_status="Sold",
        events=[],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) is None


def test_completed_without_seller_acceptance_is_unattributed_in_sql(isolated_session):
    category, buyer, seller_a, _ = _parties(isolated_session)
    transaction, _ = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Completed",
        product_status="Sold",
        events=[("SELLER_CONFIRMED", seller_a.user_id)],
    )

    assert _attributed_seller_id(isolated_session, transaction.transaction_id) is None


def test_history_keeps_historical_seller_after_product_owner_changes(isolated_session):
    category, buyer, seller_a, seller_b = _parties(isolated_session)
    transaction, product = _transaction(
        isolated_session,
        category,
        buyer,
        seller_a,
        status="Completed",
        product_status="Sold",
        events=[("SELLER_ACCEPTED", seller_a.user_id)],
    )
    product.seller_id = seller_b.user_id
    isolated_session.flush()

    purchase_history = _transaction_history(isolated_session, buyer.user_id, buyer=True)
    seller_a_history = _transaction_history(isolated_session, seller_a.user_id, buyer=False)
    seller_b_history = _transaction_history(isolated_session, seller_b.user_id, buyer=False)

    assert purchase_history[0]["transaction_id"] == transaction.transaction_id
    assert purchase_history[0]["seller"]["user_id"] == seller_a.user_id
    assert seller_a_history[0]["transaction_id"] == transaction.transaction_id
    assert seller_b_history == []


def test_buyer_purchase_history_keeps_transaction_when_historical_seller_is_null(
    isolated_session,
):
    category, buyer, _, seller_b = _parties(isolated_session)
    transaction, product = _transaction(
        isolated_session,
        category,
        buyer,
        seller_b,
        status="Completed",
        product_status="Sold",
        events=[],
    )

    purchase_history = _transaction_history(isolated_session, buyer.user_id, buyer=True)
    seller_b_history = _transaction_history(isolated_session, seller_b.user_id, buyer=False)

    assert purchase_history[0]["transaction_id"] == transaction.transaction_id
    assert purchase_history[0]["seller"] is None
    assert seller_b_history == []


def test_transaction_history_allows_nullable_seller_without_optional_unrelated_fields():
    payload = {
        "transaction_id": 1,
        "product_id": 2,
        "amount": 45000,
        "status": "Completed",
        "transaction_date": datetime(2026, 11, 18),
        "product_title": "Test product",
        "buyer": {"user_id": 3, "full_name": "Buyer"},
        "seller": None,
    }

    result = schemas.TransactionHistoryOut.model_validate(payload)
    assert result.seller is None

    with pytest.raises(ValidationError):
        schemas.TransactionHistoryOut.model_validate(
            {key: value for key, value in payload.items() if key != "buyer"}
        )
    with pytest.raises(ValidationError):
        schemas.TransactionHistoryOut.model_validate(
            {key: value for key, value in payload.items() if key != "product_title"}
        )

    valid_seller = dict(payload)
    valid_seller["seller"] = {"user_id": 4, "full_name": "Seller"}
    assert schemas.TransactionHistoryOut.model_validate(valid_seller).seller.user_id == 4
