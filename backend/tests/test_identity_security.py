import hashlib

import os
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.cookies import SimpleCookie
from pathlib import Path

import jwt
import pytest

from fastapi import HTTPException, Request, Response
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import sessionmaker

import main
import models
import schemas
import security
from database import Base
from email_delivery import EmailDeliveryError
from rate_limit import enforce_rate_limit


class FakeEmailSender:
    def __init__(self):
        self.sent = []
        self.fail = False

    def send_verification_email(self, recipient, token, purpose):
        if self.fail:
            raise EmailDeliveryError("test delivery failure")
        self.sent.append({"recipient": recipient, "token": token, "purpose": purpose})


def _request_from_ip(ip="192.0.2.10", token=None):
    headers = []
    if token:
        headers.append((b"cookie", f"access_token={token}".encode("ascii")))
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/test",
            "headers": headers,
            "client": (ip, 12345),
            "server": ("test", 80),
            "scheme": "https",
            "query_string": b"",
        }
    )


def _register(db, sender, student_id="25520901", ip="192.0.2.10"):
    request = _request_from_ip(ip)
    body = schemas.RegisterRequest(
        email=f"{student_id}@gm.uit.edu.vn",
        student_id=student_id,
        full_name="Sinh viên kiểm thử",
        password="Matkhau123",
    )
    return main.register(body, request, db, sender)


def _login(db, email, password="Matkhau123", ip="192.0.2.10"):
    response = Response()
    result = main.login(
        schemas.LoginRequest(email=email, password=password),
        _request_from_ip(ip),
        response,
        db,
    )
    cookie_header = result.headers.get("set-cookie") if isinstance(result, Response) else response.headers.get("set-cookie")
    cookie = SimpleCookie()
    cookie.load(cookie_header or "")
    token = cookie["access_token"].value if "access_token" in cookie else None
    return result, token, response


def _verify(db, token, ip="192.0.2.10"):
    return main.verify_email(
        schemas.EmailVerificationRequest(token=token),
        _request_from_ip(ip),
        db,
    )


def test_registration_creates_unverified_user_and_stores_only_token_hash(session_factory):
    sender = FakeEmailSender()
    with session_factory() as session:
        result = _register(session, sender)
        user = session.scalar(select(models.User).where(models.User.email == sender.sent[0]["recipient"]))
        token = session.scalar(
            select(models.EmailVerificationToken).where(
                models.EmailVerificationToken.user_id == user.user_id
            )
        )
        assert result["data"].email_verified is False
        assert user.email_verified_at is None
        assert token.token_hash == hashlib.sha256(sender.sent[0]["token"].encode("ascii")).hexdigest()
        assert sender.sent[0]["token"] not in token.token_hash


def test_unverified_login_is_limited_and_resend_uses_authenticated_account(session_factory):
    sender = FakeEmailSender()
    with session_factory() as session:
        _register(session, sender)
        result, cookie_token, _ = _login(session, "25520901@gm.uit.edu.vn")
        assert result.status_code == 403
        assert result.body == b'{"detail":"EMAIL_NOT_VERIFIED"}'
        assert cookie_token
        with pytest.raises(HTTPException) as denied:
            security.get_current_user(
                security.get_authenticated_user(
                    _request_from_ip(token=cookie_token),
                    session,
                )
            )
        assert denied.value.status_code == 403

        user = session.scalar(select(models.User).where(models.User.student_id == "25520901"))
        sent_before = len(sender.sent)
        resent = main.resend_email_verification(
            _request_from_ip(token=cookie_token),
            session,
            sender,
            user,
        )
        assert resent["status"] == "success"
        assert len(sender.sent) == sent_before


def test_valid_verification_is_one_time_and_cannot_verify_another_account(session_factory):
    sender = FakeEmailSender()
    with session_factory() as session:
        _register(session, sender, "25520901")
        first_token = sender.sent[-1]["token"]
        _register(session, sender, "25520902")

        assert _verify(session, first_token)["status"] == "success"
        with pytest.raises(HTTPException) as replay:
            _verify(session, first_token)
        assert replay.value.status_code == 400

        first = session.scalar(select(models.User).where(models.User.student_id == "25520901"))
        second = session.scalar(select(models.User).where(models.User.student_id == "25520902"))
        assert first.email_verified_at is not None
        assert second.email_verified_at is None


def test_expired_verification_token_is_rejected(session_factory):
    sender = FakeEmailSender()
    with session_factory() as session:
        _register(session, sender)
        sent_token = sender.sent[-1]["token"]
        token = session.scalar(
            select(models.EmailVerificationToken).where(
                models.EmailVerificationToken.token_hash
                == hashlib.sha256(sent_token.encode("ascii")).hexdigest()
            )
        )
        token.created_at = models.utcnow() - timedelta(minutes=2)
        token.expires_at = models.utcnow() - timedelta(minutes=1)
        session.commit()

        with pytest.raises(HTTPException) as expired:
            _verify(session, sent_token)
        assert expired.value.status_code == 400
        assert expired.value.detail == "EMAIL_VERIFICATION_INVALID_OR_EXPIRED"


def test_email_change_keeps_old_address_until_new_address_is_verified(session_factory):
    sender = FakeEmailSender()
    with session_factory() as session:
        _register(session, sender)
        _verify(session, sender.sent[-1]["token"])
        user = session.scalar(select(models.User).where(models.User.student_id == "25520901"))
        user.email = "legacy@gm.uit.edu.vn"
        session.commit()
        _, login_token, _ = _login(session, "legacy@gm.uit.edu.vn")
        response = Response()

        result = main.request_email_change(
            schemas.EmailChangeRequest(
                current_password="Matkhau123",
                new_email="25520901@gm.uit.edu.vn",
            ),
            _request_from_ip(token=login_token),
            response,
            session,
            sender,
            user,
        )
        assert result["status"] == "success"
        assert "max-age=0" in response.headers["set-cookie"].lower()
        assert user.email == "legacy@gm.uit.edu.vn"
        assert user.pending_email == "25520901@gm.uit.edu.vn"

        _verify(session, sender.sent[-1]["token"])
        assert user.email == "25520901@gm.uit.edu.vn"
        assert user.pending_email is None
        assert user.email_verified_at is not None


def test_email_change_rejects_address_not_owned_by_student_id(session_factory):
    sender = FakeEmailSender()
    with session_factory() as session:
        _register(session, sender)
        _verify(session, sender.sent[-1]["token"])
        _, login_token, _ = _login(session, "25520901@gm.uit.edu.vn")
        user = session.scalar(select(models.User).where(models.User.student_id == "25520901"))

        with pytest.raises(HTTPException) as mismatch:
            main.request_email_change(
                schemas.EmailChangeRequest(
                    current_password="Matkhau123",
                    new_email="25520902@gm.uit.edu.vn",
                ),
                _request_from_ip(token=login_token),
                Response(),
                session,
                sender,
                user,
            )
        assert mismatch.value.status_code == 400
        assert user.pending_email is None
        assert user.email == "25520901@gm.uit.edu.vn"


def test_resend_observes_database_cooldown_and_sends_after_cooldown(session_factory, monkeypatch):
    sender = FakeEmailSender()
    monkeypatch.setenv("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", "3600")
    with session_factory() as session:
        _register(session, sender)
        _, login_token, _ = _login(session, "25520901@gm.uit.edu.vn")
        user = session.scalar(select(models.User).where(models.User.student_id == "25520901"))
        original_count = len(sender.sent)

        main.resend_email_verification(
            _request_from_ip(token=login_token), session, sender, user
        )
        assert len(sender.sent) == original_count
        session.execute(
            update(models.EmailVerificationToken).values(
                created_at=models.utcnow() - timedelta(seconds=3601)
            )
        )
        session.commit()
        main.resend_email_verification(
            _request_from_ip(token=login_token), session, sender, user
        )
        assert len(sender.sent) == original_count + 1


def test_failed_email_delivery_never_returns_or_persists_raw_token(session_factory):
    sender = FakeEmailSender()
    sender.fail = True
    with session_factory() as session:
        with pytest.raises(HTTPException) as failure:
            _register(session, sender)
        assert failure.value.status_code == 503
        assert "token" not in failure.value.detail.lower()
        user = session.scalar(select(models.User).where(models.User.student_id == "25520901"))
        token = session.scalar(
            select(models.EmailVerificationToken).where(
                models.EmailVerificationToken.user_id == user.user_id
            )
        )
        assert token.token_hash
        assert user.email_verified_at is None


def test_logout_and_password_change_revoke_prior_sessions(session_factory):
    sender = FakeEmailSender()
    with session_factory() as session:
        _register(session, sender, "25520901")
        _verify(session, sender.sent[-1]["token"])
        _, logout_token, _ = _login(session, "25520901@gm.uit.edu.vn")
        user = session.scalar(select(models.User).where(models.User.student_id == "25520901"))
        response = Response()
        assert main.logout(
            _request_from_ip(token=logout_token), response, session, user
        )["status"] == "success"
        with pytest.raises(HTTPException) as revoked:
            security.get_authenticated_user(_request_from_ip(token=logout_token), session)
        assert revoked.value.status_code == 401

        _register(session, sender, "25520902")
        _verify(session, sender.sent[-1]["token"])
        _, password_token, _ = _login(session, "25520902@gm.uit.edu.vn")
        password_user = session.scalar(
            select(models.User).where(models.User.student_id == "25520902")
        )
        password_response = Response()
        result = main.change_my_password(
            schemas.ChangePasswordRequest(
                current_password="Matkhau123",
                new_password="Matkhau456",
            ),
            _request_from_ip(token=password_token),
            password_response,
            session,
            password_user,
        )
        assert result["status"] == "success"
        with pytest.raises(HTTPException):
            security.get_authenticated_user(
                _request_from_ip(token=password_token),
                session,
            )
        _, next_token, _ = _login(session, "25520902@gm.uit.edu.vn", "Matkhau456")
        assert next_token


def test_expired_and_legacy_jwts_are_rejected(session_factory):
    sender = FakeEmailSender()
    with session_factory() as session:
        _register(session, sender)
        _verify(session, sender.sent[-1]["token"])
        user = session.scalar(select(models.User).where(models.User.student_id == "25520901"))
        now = models.utcnow()
        secret = os.environ["JWT_SECRET"]
        expired = jwt.encode(
            {
                "sub": str(user.user_id),
                "iat": now - timedelta(hours=2),
                "exp": now - timedelta(hours=1),
                "ver": user.session_version,
            },
            secret,
            algorithm="HS256",
        )
        legacy = jwt.encode(
            {
                "sub": str(user.user_id),
                "iat": now,
                "exp": now + timedelta(hours=1),
            },
            secret,
            algorithm="HS256",
        )
        for token in (expired, legacy):
            with pytest.raises(HTTPException) as invalid:
                security.get_authenticated_user(_request_from_ip(token=token), session)
            assert invalid.value.status_code == 401


def test_database_rate_limit_tracks_account_across_ip_rotation_and_hashes_identifiers(
    session_factory, monkeypatch
):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_IP", "10")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_ACCOUNT", "1")
    with session_factory() as session:
        enforce_rate_limit(
            session,
            _request_from_ip("192.0.2.10"),
            "LOGIN",
            "student@example.test",
        )
    with session_factory() as session:
        with pytest.raises(HTTPException) as limited:
            enforce_rate_limit(
                session,
                _request_from_ip("192.0.2.11"),
                "LOGIN",
                "student@example.test",
            )
    assert limited.value.status_code == 429
    assert limited.value.headers["Retry-After"]
    with session_factory() as session:
        keys = session.scalars(select(models.RateLimitBucket.bucket_key)).all()
    assert all(len(key) == 64 for key in keys)
    assert "192.0.2.10" not in keys
    assert "student@example.test" not in keys


def test_verification_rate_limit_tracks_account_across_ip_rotation(
    session_factory, monkeypatch
):
    monkeypatch.setenv("RATE_LIMIT_VERIFY_EMAIL_IP", "10")
    monkeypatch.setenv("RATE_LIMIT_VERIFY_EMAIL_ACCOUNT", "1")
    sender = FakeEmailSender()
    with session_factory() as session:
        _register(session, sender)
        token = sender.sent[-1]["token"]
        assert _verify(session, token, ip="192.0.2.10")["status"] == "success"
        with pytest.raises(HTTPException) as replay:
            _verify(session, token, ip="192.0.2.11")
        assert replay.value.status_code == 429


def test_database_rate_limit_resets_after_window(session_factory, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_IP", "1")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_ACCOUNT", "10")
    with session_factory() as session:
        enforce_rate_limit(session, _request_from_ip(), "LOGIN", "student")
    with session_factory() as session:
        with pytest.raises(HTTPException):
            enforce_rate_limit(session, _request_from_ip(), "LOGIN", "student")
    with session_factory() as session:
        session.execute(
            update(models.RateLimitBucket).values(
                window_start=models.utcnow() - timedelta(days=1)
            )
        )
        session.commit()
    with session_factory() as session:
        enforce_rate_limit(session, _request_from_ip(), "LOGIN", "student")


def test_review_report_endpoint_uses_shared_rate_limit(session_factory, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REVIEW_REPORT_ACCOUNT", "1")
    with session_factory() as session:
        user = models.User(
            student_id="25520901",
            email="25520901@gm.uit.edu.vn",
            password_hash="fixture",
            full_name="Verified test user",
            email_verified_at=models.utcnow(),
        )
        session.add(user)
        session.commit()
        body = schemas.ReviewReportCreate(reason_code="OTHER")
        with pytest.raises(HTTPException) as not_found:
            main.submit_review_report(
                999999,
                body,
                _request_from_ip(),
                session,
                user,
            )
        assert not_found.value.status_code == 404
        with pytest.raises(HTTPException) as limited:
            main.submit_review_report(
                999999,
                body,
                _request_from_ip(),
                session,
                user,
            )
        assert limited.value.status_code == 429


def test_concurrent_database_limit_never_allows_more_than_configured(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_IP", "100")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_ACCOUNT", "5")
    database_path = Path(__file__).resolve().parent / f".identity-rate-limit-{uuid.uuid4().hex}.sqlite"
    engine = create_engine(
        f"sqlite:///{database_path}",
        connect_args={"timeout": 30},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def consume(index):
        with factory() as session:
            try:
                enforce_rate_limit(
                    session,
                    _request_from_ip(f"192.0.2.{index + 1}"),
                    "LOGIN",
                    "same-account",
                )
                return 200
            except HTTPException as exc:
                return exc.status_code

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(consume, range(16)))
        assert statuses.count(200) == 5
        assert statuses.count(429) == 11
    finally:
        engine.dispose()
        database_path.unlink(missing_ok=True)


def test_sqlite_migration_keeps_legacy_accounts_unverified():
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE users (user_id INTEGER PRIMARY KEY, email VARCHAR(100) NOT NULL)"
    )
    connection.execute(
        "INSERT INTO users (user_id, email) VALUES (1, '25520999@gm.uit.edu.vn')"
    )
    migration_path = (
        Path(__file__).resolve().parents[2]
        / "database_scripts"
        / "migrations"
        / "20261201_identity_security.sqlite.sql"
    )
    connection.executescript(migration_path.read_text(encoding="utf-8"))
    row = connection.execute(
        "SELECT email_verified_at, pending_email, session_version FROM users WHERE user_id = 1"
    ).fetchone()
    assert row == (None, None, 0)
    assert connection.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN "
        "('email_verification_tokens', 'rate_limit_buckets')"
    ).fetchone()[0] == 2
    connection.close()
