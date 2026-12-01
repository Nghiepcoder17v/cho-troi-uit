import io
import sqlite3
from pathlib import Path

import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select, update

import main
import models
import schemas
from media_storage import LocalFileMediaStorage


def _png_bytes(size=(32, 32)):
    buffer = io.BytesIO()
    Image.new("RGBA", size, (30, 80, 150, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_release_audit_is_atomic_and_appears_in_detail(session_factory):
    with session_factory() as session:
        moderator = models.User(
            student_id="25530001",
            email="25530001@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Moderator",
            email_verified_at=models.utcnow(),
        )
        reporter = models.User(
            student_id="25530002",
            email="25530002@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Reporter",
            email_verified_at=models.utcnow(),
        )
        reviewer = models.User(
            student_id="25530003",
            email="25530003@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Reviewer",
            email_verified_at=models.utcnow(),
        )
        reviewee = models.User(
            student_id="25530004",
            email="25530004@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Reviewee",
            email_verified_at=models.utcnow(),
        )
        session.add_all([moderator, reporter, reviewer, reviewee])
        session.flush()
        category = session.scalar(select(models.Category).limit(1))
        product = models.Product(
            seller_id=reviewee.user_id,
            category_id=category.category_id,
            title="Test product",
            price=100,
            condition="Good",
        )
        session.add(product)
        session.flush()
        transaction = models.Transaction(
            product_id=product.product_id,
            buyer_id=reporter.user_id,
            status="Completed",
            amount=100,
        )
        session.add(transaction)
        session.flush()
        review = models.Review(
            transaction_id=transaction.transaction_id,
            reviewer_id=reporter.user_id,
            reviewee_id=reviewee.user_id,
            rating=5,
            comment="Test",
        )
        session.add(review)
        session.flush()
        report = models.ReviewReport(
            review_id=review.review_id,
            reporter_user_id=reporter.user_id,
            reason_code="OTHER",
            status="InReview",
            assigned_moderator_user_id=moderator.user_id,
        )
        session.add(report)
        session.commit()

        result = main.release_review_moderation_report(
            report.report_id,
            schemas.ReviewReportReleaseRequest(reason="  Không đủ bằng chứng  "),
            session,
            (moderator, "MODERATOR"),
        )
        release = session.scalar(select(models.ReviewReportRelease))
        assert result["data"]["releases"][0]["reason"] == "Không đủ bằng chứng"
        assert release.actor_user_id == moderator.user_id
        assert release.reason == "Không đủ bằng chứng"
        assert report.status == "Submitted"


def test_release_history_is_append_only(session_factory):
    with session_factory() as session:
        user = models.User(
            student_id="25530005",
            email="25530005@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Actor",
            email_verified_at=models.utcnow(),
        )
        reporter = models.User(
            student_id="25530006",
            email="25530006@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Reporter",
            email_verified_at=models.utcnow(),
        )
        reviewee = models.User(
            student_id="25530007",
            email="25530007@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Reviewee",
            email_verified_at=models.utcnow(),
        )
        session.add_all([user, reporter, reviewee])
        session.flush()
        category = session.scalar(select(models.Category).limit(1))
        product = models.Product(
            seller_id=reviewee.user_id,
            category_id=category.category_id,
            title="Test",
            price=100,
            condition="Good",
        )
        session.add(product)
        session.flush()
        transaction = models.Transaction(
            product_id=product.product_id,
            buyer_id=reporter.user_id,
            status="Completed",
            amount=100,
        )
        session.add(transaction)
        session.flush()
        review = models.Review(
            transaction_id=transaction.transaction_id,
            reviewer_id=reporter.user_id,
            reviewee_id=reviewee.user_id,
            rating=4,
        )
        session.add(review)
        session.flush()
        report = models.ReviewReport(
            review_id=review.review_id,
            reporter_user_id=reporter.user_id,
            reason_code="OTHER",
            status="Submitted",
        )
        session.add(report)
        session.flush()
        release = models.ReviewReportRelease(
            report_id=report.report_id,
            actor_user_id=user.user_id,
            reason="Audit reason",
            created_at=models.utcnow(),
        )
        session.add(release)
        session.commit()

        with pytest.raises(Exception):
            session.execute(
                update(models.ReviewReportRelease)
                .where(models.ReviewReportRelease.release_id == release.release_id)
                .values(reason="Changed")
            )
            session.commit()


def test_valid_png_upload_reorder_cover_and_delete(session_factory, tmp_path):
    with session_factory() as session:
        seller = models.User(
            student_id="25530008",
            email="25530008@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Seller",
            email_verified_at=models.utcnow(),
        )
        session.add(seller)
        session.flush()
        category = session.scalar(select(models.Category).limit(1))
        product = models.Product(
            seller_id=seller.user_id,
            category_id=category.category_id,
            title="Media product",
            price=100,
            condition="Good",
        )
        session.add(product)
        session.commit()

        cleaned, mime, width, height = main._clean_image(_png_bytes())
        storage = LocalFileMediaStorage(tmp_path)
        first = models.ProductMedia(
            product_id=product.product_id,
            uploader_user_id=seller.user_id,
            object_key=f"products/{product.product_id}/first.png",
            content_type=mime,
            size_bytes=len(cleaned),
            width=width,
            height=height,
            sort_order=0,
            is_cover=True,
            lifecycle="Active",
        )
        second = models.ProductMedia(
            product_id=product.product_id,
            uploader_user_id=seller.user_id,
            object_key=f"products/{product.product_id}/second.png",
            content_type=mime,
            size_bytes=len(cleaned),
            width=width,
            height=height,
            sort_order=1,
            is_cover=False,
            lifecycle="Active",
        )
        session.add_all([first, second])
        storage.put_bytes(first.object_key, cleaned, mime)
        storage.put_bytes(second.object_key, cleaned, mime)
        session.commit()

        result = main.reorder_product_media(
            product.product_id,
            schemas.ProductMediaOrderRequest(media_ids=[second.media_id, first.media_id]),
            session,
            seller,
        )
        assert result["status"] == "success"

        cover = main.set_product_media_cover(
            product.product_id,
            second.media_id,
            session,
            seller,
        )
        assert cover["data"]["is_cover"] is True

        deleted = main.delete_product_media(
            product.product_id,
            second.media_id,
            session,
            seller,
            storage,
        )
        assert deleted["status"] == "success"
        active = main._active_media(session, product.product_id)
        assert [item.media_id for item in active] == [first.media_id]
        assert active[0].is_cover is True


def test_media_rejects_corrupt_and_svg_payload(session_factory, tmp_path):
    with pytest.raises(HTTPException) as corrupt:
        main._clean_image(b"not-an-image")
    assert corrupt.value.status_code == 415
    with pytest.raises(HTTPException) as svg:
        main._clean_image(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")
    assert svg.value.status_code == 415


def test_sqlite_migration_creates_release_and_media_objects():
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE users (user_id INTEGER PRIMARY KEY, email VARCHAR(100) NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE review_reports (report_id INTEGER PRIMARY KEY)"
    )
    connection.execute(
        "CREATE TABLE products (product_id INTEGER PRIMARY KEY)"
    )
    migration_path = (
        Path(__file__).resolve().parents[2]
        / "database_scripts"
        / "migrations"
        / "20261202_phase3_moderation_release_media.sqlite.sql"
    )
    connection.executescript(migration_path.read_text(encoding="utf-8"))
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert {"review_report_releases", "product_media"} <= tables
    connection.close()
