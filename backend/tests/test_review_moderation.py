import pytest

import models
from conftest import register_and_login
from main import _escalate_review_report, _review_escalation_history
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


def _user_id(client, headers):
    return client.get("/api/users/me", headers=headers).json()["data"]["user_id"]


def _assign_role(session_factory, user_id, role_code):
    with session_factory() as session:
        if session.get(models.Role, role_code) is None:
            session.add(models.Role(role_code=role_code, description=f"Test {role_code}"))
            session.flush()
        session.add(
            models.UserRoleAssignment(
                user_id=user_id,
                role_code=role_code,
                grant_reason="Automated moderation test",
            )
        )
        session.commit()


def _complete_review_transaction(
    client,
    buyer_headers,
    seller_headers,
    product_id,
):
    transaction_id = client.post(
        "/api/transactions",
        headers=buyer_headers,
        json={"product_id": product_id, "amount": 45000},
    ).json()["data"]["transaction_id"]
    assert client.post(
        f"/api/transactions/{transaction_id}/accept",
        headers=seller_headers,
    ).status_code == 200
    assert client.post(
        f"/api/transactions/{transaction_id}/confirm-completion",
        headers=buyer_headers,
    ).status_code == 200
    assert client.post(
        f"/api/transactions/{transaction_id}/confirm-completion",
        headers=seller_headers,
    ).status_code == 200
    return transaction_id


def _create_review(client, buyer_headers, seller_headers, product_id):
    transaction_id = _complete_review_transaction(
        client,
        buyer_headers,
        seller_headers,
        product_id,
    )
    response = client.post(
        f"/api/transactions/{transaction_id}/reviews",
        headers=buyer_headers,
        json={"rating": 5, "comment": "Review to moderate"},
    )
    assert response.status_code == 201
    return response.json()["data"]["review_id"]


def test_review_report_requires_authentication(client, product_id):
    response = client.post(
        "/api/reviews/999999/reports",
        json={"reason_code": "OTHER", "description": "Test"},
    )
    assert response.status_code == 401


def test_review_report_missing_review_returns_404(client, buyer_headers):
    response = client.post(
        "/api/reviews/999999/reports",
        headers=buyer_headers,
        json={"reason_code": "OTHER"},
    )
    assert response.status_code == 404


def test_author_cannot_report_own_review(
    client,
    buyer_headers,
    seller_headers,
    product_id,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    response = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=buyer_headers,
        json={"reason_code": "OTHER"},
    )
    assert response.status_code == 400


def test_normal_review_report_is_submitted(
    client,
    buyer_headers,
    seller_headers,
    product_id,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    outsider = register_and_login(client, "25520031")
    response = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER", "description": "Public report"},
    )
    assert response.status_code == 201
    assert response.json()["data"]["status"] == "Submitted"


def test_duplicate_active_review_report_returns_409(
    client,
    buyer_headers,
    seller_headers,
    product_id,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    outsider = register_and_login(client, "25520032")
    first = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    )
    duplicate = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    )
    assert first.status_code == 201
    assert duplicate.status_code == 409


def test_different_reporters_may_report_same_review(
    client,
    buyer_headers,
    seller_headers,
    product_id,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    reporter_a = register_and_login(client, "25520033")
    reporter_b = register_and_login(client, "25520034")
    assert client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_a,
        json={"reason_code": "OTHER"},
    ).status_code == 201
    assert client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_b,
        json={"reason_code": "OTHER"},
    ).status_code == 201


def test_own_report_outcomes_are_isolated(
    client,
    buyer_headers,
    seller_headers,
    product_id,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    reporter_a = register_and_login(client, "25520035")
    reporter_b = register_and_login(client, "25520036")
    client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_a,
        json={"reason_code": "OTHER"},
    )
    client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_b,
        json={"reason_code": "OTHER"},
    )
    own = client.get("/api/reviews/reports/mine", headers=reporter_a)
    assert own.status_code == 200
    assert len(own.json()["data"]) == 1
    assert own.json()["data"][0]["review_id"] == review_id


def test_hidden_review_cannot_be_reported(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    with session_factory() as session:
        admin = models.User(
            student_id="25520037",
            email="25520037@gm.uit.edu.vn",
            password_hash="test",
            full_name="Admin",
        )
        session.add(admin)
        session.flush()
        session.add(
            models.ReviewModeration(
                review_id=review_id,
                status="Hidden",
                updated_by_user_id=admin.user_id,
                reason="Already hidden",
            )
        )
        session.commit()
    outsider = register_and_login(client, "25520038")
    response = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    )
    assert response.status_code == 409


def test_moderator_queue_requires_moderator(
    client,
    buyer_headers,
):
    assert client.get("/api/moderation/review-reports").status_code == 401
    assert client.get(
        "/api/moderation/review-reports",
        headers=buyer_headers,
    ).status_code == 403


def test_moderator_claim_release_and_dismiss(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    outsider = register_and_login(client, "25520039")
    submit = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    )
    report_id = submit.json()["data"]["report_id"]
    moderator_headers = register_and_login(client, "25520040")
    _assign_role(session_factory, _user_id(client, moderator_headers), "MODERATOR")

    queue = client.get(
        "/api/moderation/review-reports",
        headers=moderator_headers,
    )
    assert queue.status_code == 200
    assert queue.json()["data"][0]["report_id"] == report_id

    claimed = client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=moderator_headers,
    )
    assert claimed.status_code == 200
    assert claimed.json()["data"]["status"] == "InReview"

    second_moderator = register_and_login(client, "25520041")
    _assign_role(session_factory, _user_id(client, second_moderator), "MODERATOR")
    stolen = client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=second_moderator,
    )
    assert stolen.status_code == 409

    released = client.post(
        f"/api/moderation/review-reports/{report_id}/release",
        headers=moderator_headers,
        json={"reason": "Release for requeue"},
    )
    assert released.status_code == 200
    assert released.json()["data"]["status"] == "Submitted"

    claimed_again = client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=moderator_headers,
    )
    assert claimed_again.status_code == 200
    dismissed = client.post(
        f"/api/moderation/review-reports/{report_id}/decision",
        headers=moderator_headers,
        json={"decision": "Dismiss", "reason": "No violation"},
    )
    assert dismissed.status_code == 200
    assert dismissed.json()["data"]["status"] == "Dismissed"


def test_release_authorization_requires_exact_assignee(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    reporter_a = register_and_login(client, "25520064")
    reporter_b = register_and_login(client, "25520065")
    report_a = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_a,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    report_b = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_b,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]

    moderator_a = register_and_login(client, "25520066")
    moderator_a_id = _user_id(client, moderator_a)
    _assign_role(session_factory, moderator_a_id, "MODERATOR")
    assert client.post(
        f"/api/moderation/review-reports/{report_a}/claim",
        headers=moderator_a,
    ).status_code == 200

    moderator_b = register_and_login(client, "25520067")
    _assign_role(session_factory, _user_id(client, moderator_b), "MODERATOR")
    denied_moderator = client.post(
        f"/api/moderation/review-reports/{report_a}/release",
        headers=moderator_b,
        json={"reason": "Moderator B cannot release"},
    )
    assert denied_moderator.status_code == 403

    admin_headers = register_and_login(client, "25520068")
    admin_id = _user_id(client, admin_headers)
    _assign_role(session_factory, admin_id, "ADMIN")
    denied_admin = client.post(
        f"/api/moderation/review-reports/{report_a}/release",
        headers=admin_headers,
        json={"reason": "Admin cannot override assignee"},
    )
    assert denied_admin.status_code == 403

    valid_moderator = client.post(
        f"/api/moderation/review-reports/{report_a}/release",
        headers=moderator_a,
        json={"reason": "Assignee releases report"},
    )
    assert valid_moderator.status_code == 200
    assert valid_moderator.json()["data"]["status"] == "Submitted"

    assert client.post(
        f"/api/moderation/review-reports/{report_b}/claim",
        headers=admin_headers,
    ).status_code == 200
    valid_admin = client.post(
        f"/api/moderation/review-reports/{report_b}/release",
        headers=admin_headers,
        json={"reason": "Admin releases own assignment"},
    )
    assert valid_admin.status_code == 200
    assert valid_admin.json()["data"]["status"] == "Submitted"

    with session_factory() as session:
        released_a = session.get(models.ReviewReport, report_a)
        released_b = session.get(models.ReviewReport, report_b)
        assert released_a.status == "Submitted"
        assert released_a.assigned_moderator_user_id is None
        assert released_b.status == "Submitted"
        assert released_b.assigned_moderator_user_id is None
        assert session.query(models.ReviewModeration).filter_by(
            review_id=review_id
        ).count() == 0
        assert session.query(models.ReviewModerationAction).filter_by(
            review_id=review_id
        ).count() == 0


def test_moderator_escalates_but_cannot_select_actioned(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    outsider = register_and_login(client, "25520042")
    report_id = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    moderator_headers = register_and_login(client, "25520043")
    _assign_role(session_factory, _user_id(client, moderator_headers), "MODERATOR")
    claimed = client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=moderator_headers,
    )
    assert claimed.status_code == 200
    with session_factory() as session:
        before_escalation = session.get(models.ReviewReport, report_id)
        started_at = before_escalation.review_started_at
        moderator_id = before_escalation.assigned_moderator_user_id
        assert started_at is not None
        assert moderator_id == _user_id(client, moderator_headers)

    escalated = client.post(
        f"/api/moderation/review-reports/{report_id}/decision",
        headers=moderator_headers,
        json={"decision": "Escalate", "reason": "Needs review"},
    )
    assert escalated.status_code == 200
    assert escalated.json()["data"]["status"] == "Escalated"
    assert escalated.json()["data"]["assigned_moderator_user_id"] is None
    assert escalated.json()["data"]["review_started_at"] is not None

    second_moderator = register_and_login(client, "25520051")
    _assign_role(session_factory, _user_id(client, second_moderator), "MODERATOR")
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=moderator_headers,
    ).status_code == 403
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=second_moderator,
    ).status_code == 403
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/release",
        headers=second_moderator,
        json={"reason": "Not assigned"},
    ).status_code == 409
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/decision",
        headers=second_moderator,
        json={"decision": "Dismiss", "reason": "Not assigned"},
    ).status_code == 409

    admin_headers = register_and_login(client, "25520052")
    admin_id = _user_id(client, admin_headers)
    _assign_role(session_factory, admin_id, "ADMIN")
    claimed_by_admin = client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=admin_headers,
    )
    assert claimed_by_admin.status_code == 200
    assert claimed_by_admin.json()["data"]["status"] == "InReview"
    assert claimed_by_admin.json()["data"]["assigned_moderator_user_id"] == admin_id
    with session_factory() as session:
        recovered = session.get(models.ReviewReport, report_id)
        assert recovered.review_started_at == started_at

    dismissed = client.post(
        f"/api/moderation/review-reports/{report_id}/decision",
        headers=admin_headers,
        json={"decision": "Dismiss", "reason": "Admin resolution"},
    )
    assert dismissed.status_code == 200
    assert dismissed.json()["data"]["status"] == "Dismissed"
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=admin_headers,
    ).status_code == 409
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/release",
        headers=admin_headers,
        json={"reason": "Already terminal"},
    ).status_code == 409
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/decision",
        headers=admin_headers,
        json={"decision": "Dismiss", "reason": "Already terminal"},
    ).status_code == 409

    actioned = client.post(
        f"/api/moderation/review-reports/{report_id}/decision",
        headers=moderator_headers,
        json={"decision": "Actioned", "reason": "Invalid"},
    )
    assert actioned.status_code == 422


def test_admin_cannot_claim_report_assigned_to_moderator(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    reporter = register_and_login(client, "25520053")
    report_id = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    moderator = register_and_login(client, "25520054")
    _assign_role(session_factory, _user_id(client, moderator), "MODERATOR")
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=moderator,
    ).status_code == 200
    admin = register_and_login(client, "25520055")
    _assign_role(session_factory, _user_id(client, admin), "ADMIN")
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=admin,
    ).status_code == 409


def test_admin_hide_restore_and_detail(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    outsider = register_and_login(client, "25520044")
    submit = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    )
    report_id = submit.json()["data"]["report_id"]
    admin_headers = register_and_login(client, "25520045")
    admin_id = _user_id(client, admin_headers)
    _assign_role(session_factory, admin_id, "ADMIN")

    hidden = client.post(
        f"/api/moderation/reviews/{review_id}/hide",
        headers=admin_headers,
        json={"reason": "Hide abusive review", "report_id": report_id},
    )
    assert hidden.status_code == 200

    with session_factory() as session:
        moderation = session.get(models.ReviewModeration, review_id)
        actions = session.query(models.ReviewModerationAction).filter_by(
            review_id=review_id
        ).all()
        report = session.get(models.ReviewReport, report_id)
        assert moderation.status == "Hidden"
        assert len(actions) == 1
        assert actions[0].action_type == "Hide"
        assert report.status == "Actioned"

    assert client.post(
        f"/api/moderation/review-reports/{report_id}/claim",
        headers=admin_headers,
    ).status_code == 409
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/release",
        headers=admin_headers,
        json={"reason": "Already terminal"},
    ).status_code == 409
    assert client.post(
        f"/api/moderation/review-reports/{report_id}/decision",
        headers=admin_headers,
        json={"decision": "Dismiss", "reason": "Already terminal"},
    ).status_code == 409

    detail = client.get(
        f"/api/moderation/reviews/{review_id}",
        headers=admin_headers,
    )
    assert detail.status_code == 200
    assert detail.json()["data"]["moderation"]["status"] == "Hidden"
    assert len(detail.json()["data"]["actions"]) == 1

    second_hide = client.post(
        f"/api/moderation/reviews/{review_id}/hide",
        headers=admin_headers,
        json={"reason": "Duplicate hide"},
    )
    assert second_hide.status_code == 409

    restored = client.post(
        f"/api/moderation/reviews/{review_id}/restore",
        headers=admin_headers,
        json={"reason": "Restore after resolution"},
    )
    assert restored.status_code == 200

    with session_factory() as session:
        actions = session.query(models.ReviewModerationAction).filter_by(
            review_id=review_id
        ).order_by(models.ReviewModerationAction.moderation_action_id).all()
        assert [action.action_type for action in actions] == ["Hide", "Restore"]


def test_moderator_cannot_hide_or_restore(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    moderator_headers = register_and_login(client, "25520046")
    _assign_role(session_factory, _user_id(client, moderator_headers), "MODERATOR")
    assert client.post(
        f"/api/moderation/reviews/{review_id}/hide",
        headers=moderator_headers,
        json={"reason": "Not allowed"},
    ).status_code == 403
    assert client.post(
        f"/api/moderation/reviews/{review_id}/restore",
        headers=moderator_headers,
        json={"reason": "Not allowed"},
    ).status_code == 403
    assert client.get(
        f"/api/moderation/reviews/{review_id}",
        headers=moderator_headers,
    ).status_code == 403


def test_restore_rejects_unresolved_report(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    outsider = register_and_login(client, "25520047")
    client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    )
    admin_headers = register_and_login(client, "25520048")
    _assign_role(session_factory, _user_id(client, admin_headers), "ADMIN")
    hidden = client.post(
        f"/api/moderation/reviews/{review_id}/hide",
        headers=admin_headers,
        json={"reason": "Hide for unresolved report"},
    )
    assert hidden.status_code == 200
    with session_factory() as session:
        moderation = session.get(models.ReviewModeration, review_id)
        actions = session.query(models.ReviewModerationAction).filter_by(
            review_id=review_id
        ).all()
        assert moderation.status == "Hidden"
        assert len(actions) == 1
        assert actions[0].action_type == "Hide"
        assert actions[0].report_id is None
    restore = client.post(
        f"/api/moderation/reviews/{review_id}/restore",
        headers=admin_headers,
        json={"reason": "Attempt restore"},
    )
    assert restore.status_code == 409


def test_report_from_another_review_cannot_hide_target(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    with session_factory() as session:
        session.get(models.Product, product_id).status = "Available"
        session.commit()
    second_review_id = _create_review(
        client,
        buyer_headers,
        seller_headers,
        product_id,
    )
    outsider = register_and_login(client, "25520049")
    report_id = client.post(
        f"/api/reviews/{second_review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    admin_headers = register_and_login(client, "25520050")
    _assign_role(session_factory, _user_id(client, admin_headers), "ADMIN")
    response = client.post(
        f"/api/moderation/reviews/{review_id}/hide",
        headers=admin_headers,
        json={"reason": "Wrong report", "report_id": report_id},
    )
    assert response.status_code == 409


def test_hiding_one_report_keeps_other_report_open(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    reporter_a = register_and_login(client, "25520058")
    reporter_b = register_and_login(client, "25520059")
    report_a = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_a,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    report_b = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_b,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    admin_headers = register_and_login(client, "25520060")
    _assign_role(session_factory, _user_id(client, admin_headers), "ADMIN")

    assert client.post(
        f"/api/moderation/reviews/{review_id}/hide",
        headers=admin_headers,
        json={"reason": "Hide one report", "report_id": report_a},
    ).status_code == 200

    with session_factory() as session:
        assert session.get(models.ReviewReport, report_a).status == "Actioned"
        assert session.get(models.ReviewReport, report_b).status == "Submitted"


def test_review_moderation_queue_pagination_and_status_filter_are_stable(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    reporter_a = register_and_login(client, "25520061")
    reporter_b = register_and_login(client, "25520062")
    report_a = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_a,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    report_b = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=reporter_b,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    with session_factory() as session:
        first = session.get(models.ReviewReport, report_a)
        second = session.get(models.ReviewReport, report_b)
        second.submitted_at = first.submitted_at
        session.commit()

    moderator_headers = register_and_login(client, "25520063")
    _assign_role(session_factory, _user_id(client, moderator_headers), "MODERATOR")
    page_one = client.get(
        "/api/moderation/review-reports?page=1&page_size=1",
        headers=moderator_headers,
    )
    page_two = client.get(
        "/api/moderation/review-reports?page=2&page_size=1",
        headers=moderator_headers,
    )
    assert page_one.status_code == 200
    assert page_two.status_code == 200
    first_page_id = page_one.json()["data"][0]["report_id"]
    second_page_id = page_two.json()["data"][0]["report_id"]
    assert first_page_id != second_page_id
    assert [first_page_id, second_page_id] == sorted([report_a, report_b])

    with session_factory() as session:
        session.get(models.ReviewReport, report_b).status = "Dismissed"
        session.commit()
    dismissed = client.get(
        "/api/moderation/review-reports?status=Dismissed",
        headers=moderator_headers,
    )
    assert dismissed.status_code == 200
    assert [item["report_id"] for item in dismissed.json()["data"]] == [report_b]


def test_hide_commit_failure_rolls_back_state_and_audit(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
    monkeypatch,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    admin_headers = register_and_login(client, "25520056")
    _assign_role(session_factory, _user_id(client, admin_headers), "ADMIN")

    def fail_commit(_session):
        raise SQLAlchemyError("injected hide failure")

    monkeypatch.setattr(Session, "commit", fail_commit)
    with pytest.raises(SQLAlchemyError):
        client.post(
            f"/api/moderation/reviews/{review_id}/hide",
            headers=admin_headers,
            json={"reason": "Injected failure"},
        )

    with session_factory() as session:
        assert session.get(models.ReviewModeration, review_id) is None
        assert session.query(models.ReviewModerationAction).filter_by(
            review_id=review_id
        ).count() == 0


def test_restore_commit_failure_rolls_back_state_and_audit(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
    monkeypatch,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    admin_headers = register_and_login(client, "25520057")
    admin_id = _user_id(client, admin_headers)
    _assign_role(session_factory, admin_id, "ADMIN")
    assert client.post(
        f"/api/moderation/reviews/{review_id}/hide",
        headers=admin_headers,
        json={"reason": "Initial hide"},
    ).status_code == 200

    def fail_commit(_session):
        raise SQLAlchemyError("injected restore failure")

    monkeypatch.setattr(Session, "commit", fail_commit)
    with pytest.raises(SQLAlchemyError):
        client.post(
            f"/api/moderation/reviews/{review_id}/restore",
            headers=admin_headers,
            json={"reason": "Injected failure"},
        )

    with session_factory() as session:
        moderation = session.get(models.ReviewModeration, review_id)
        actions = session.query(models.ReviewModerationAction).filter_by(
            review_id=review_id
        ).all()
        assert moderation.status == "Hidden"
        assert [action.action_type for action in actions] == ["Hide"]


def test_escalation_helper_appends_multiple_events_without_final_resolution(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    outsider = register_and_login(client, "25520069")
    report_id = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]
    moderator_headers = register_and_login(client, "25520070")
    moderator_id = _user_id(client, moderator_headers)
    _assign_role(session_factory, moderator_id, "MODERATOR")

    with session_factory() as session:
        report = session.get(models.ReviewReport, report_id)
        report.status = "InReview"
        report.assigned_moderator_user_id = moderator_id
        report.resolution_code = None
        report.resolution_note = None
        report.resolved_at = None
        session.flush()

        now = models.utcnow()
        _escalate_review_report(
            session,
            report,
            actor_user_id=moderator_id,
            reason="First escalation",
            occurred_at=now,
        )
        session.commit()
        report.status = "InReview"
        report.assigned_moderator_user_id = moderator_id
        session.flush()
        _escalate_review_report(
            session,
            report,
            actor_user_id=moderator_id,
            reason="Second escalation",
            occurred_at=models.utcnow(),
        )
        session.commit()

        history = _review_escalation_history(session, report_id)
        assert [event["reason"] for event in history] == [
            "First escalation",
            "Second escalation",
        ]
        assert all(event["is_legacy"] is False for event in history)
        assert all(event["actor_user_id"] == moderator_id for event in history)
        assert report.status == "Escalated"
        assert report.resolution_code is None
        assert report.resolution_note is None
        assert report.resolved_at is None


def test_escalation_insert_failure_rolls_back_status_transition(
    client,
    buyer_headers,
    seller_headers,
    product_id,
    session_factory,
    monkeypatch,
):
    review_id = _create_review(client, buyer_headers, seller_headers, product_id)
    outsider = register_and_login(client, "25520071")
    report_id = client.post(
        f"/api/reviews/{review_id}/reports",
        headers=outsider,
        json={"reason_code": "OTHER"},
    ).json()["data"]["report_id"]

    with session_factory() as session:
        moderator = models.User(
            student_id="25520072",
            email="25520072@gm.uit.edu.vn",
            password_hash="test",
            full_name="Escalation Actor",
        )
        session.add(moderator)
        session.flush()
        report = session.get(models.ReviewReport, report_id)
        report.status = "InReview"
        report.assigned_moderator_user_id = moderator.user_id
        session.commit()

        def fail_flush():
            raise SQLAlchemyError("injected escalation insert failure")

        monkeypatch.setattr(session, "flush", fail_flush)
        with pytest.raises(SQLAlchemyError):
            _escalate_review_report(
                session,
                report,
                actor_user_id=moderator.user_id,
                reason="Must roll back",
                occurred_at=models.utcnow(),
            )

        report = session.get(models.ReviewReport, report_id)
        assert report.status == "InReview"
        assert report.assigned_moderator_user_id == moderator.user_id
        assert session.query(models.ReviewReportEscalation).filter_by(
            report_id=report_id
        ).count() == 0
