import math
import os
import hashlib
import secrets
import io
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Optional

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import case, delete, func, or_, select, text, true, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, aliased, joinedload

from PIL import Image, ImageOps

import models
import schemas
from database import get_db
from email_delivery import EmailDeliveryError, EmailSender, get_email_sender
from media_storage import (
    LocalFileMediaStorage,
    MediaStorage,
    create_media_storage,
)
from rate_limit import enforce_rate_limit
from security import (
    ACCESS_TOKEN_COOKIE_NAME,
    ACCESS_TOKEN_EXPIRE_MINUTES,
    create_access_token,
    get_authenticated_user,
    get_current_user,
    require_admin,
    require_moderator,
    hash_password,
    verify_password,
)

# Lưu ý: backend KHÔNG tạo bảng. Schema nằm ở database_scripts/01_init_schema.sql

app = FastAPI(
    title="Chợ Trời UIT API",
    description="Backend API cho hệ thống giao dịch nội bộ sinh viên UIT",
    version="1.1.0",
)

cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@app.middleware("http")
async def protect_cookie_authenticated_requests(request: Request, call_next):
    # SameSite=Lax blocks cross-site POSTs. Origin validation also blocks
    # same-site requests from an untrusted sibling origin.
    if (
        request.method not in _SAFE_METHODS
        and request.cookies.get(ACCESS_TOKEN_COOKIE_NAME)
        and request.headers.get("origin") not in cors_origins
    ):
        return JSONResponse(status_code=403, content={"detail": "Origin không được phép"})
    return await call_next(request)


@app.get("/")
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(status_code=503, detail="Không kết nối được database")
    return {"status": "success", "message": "API và database đang hoạt động"}


# ==========================================================================
# 1. XÁC THỰC
# ==========================================================================
def _issue_email_token(
    db: Session,
    user: models.User,
    target_email: str,
    purpose: str,
) -> str:
    now = models.utcnow()
    ttl_minutes = int(os.getenv("EMAIL_VERIFICATION_TOKEN_TTL_MINUTES", "30"))
    if ttl_minutes < 1:
        raise RuntimeError("EMAIL_VERIFICATION_TOKEN_TTL_MINUTES must be positive")
    db.execute(
        update(models.EmailVerificationToken)
        .where(
            models.EmailVerificationToken.user_id == user.user_id,
            models.EmailVerificationToken.consumed_at.is_(None),
            models.EmailVerificationToken.invalidated_at.is_(None),
        )
        .values(invalidated_at=now)
    )
    token = secrets.token_urlsafe(32)
    db.add(
        models.EmailVerificationToken(
            user_id=user.user_id,
            token_hash=hashlib.sha256(token.encode("ascii")).hexdigest(),
            target_email=target_email,
            purpose=purpose,
            created_at=now,
            expires_at=now + timedelta(minutes=ttl_minutes),
        )
    )
    return token


def _send_email_token(
    sender: EmailSender,
    recipient: str,
    token: str,
    purpose: str,
) -> None:
    try:
        sender.send_verification_email(recipient, token, purpose)
    except EmailDeliveryError:
        raise HTTPException(
            status_code=503,
            detail="Không thể gửi email xác minh. Vui lòng thử lại sau.",
        )


def _set_access_cookie(response: Response, user: models.User) -> None:
    response.set_cookie(
        key=ACCESS_TOKEN_COOKIE_NAME,
        value=create_access_token(user.user_id, user.session_version),
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )


def _delete_access_cookie(response: Response) -> None:
    response.delete_cookie(
        key=ACCESS_TOKEN_COOKIE_NAME,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )


@app.post("/api/auth/register", response_model=schemas.UserEnvelope, status_code=201)
def register(
    body: schemas.RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
    sender: EmailSender = Depends(get_email_sender),
):
    enforce_rate_limit(db, request, "REGISTER", body.email)
    exists = db.scalar(
        select(models.User.user_id).where(
            (models.User.email == body.email) | (models.User.student_id == body.student_id)
        )
    )
    if exists:
        raise HTTPException(status_code=409, detail="Email hoặc MSSV đã được đăng ký")

    user = models.User(
        student_id=body.student_id,
        email=body.email,
        password_hash=hash_password(body.password),
        full_name=body.full_name,
        major=body.major,
    )
    db.add(user)
    try:
        db.flush()
        token = _issue_email_token(db, user, user.email, "verify")
        db.commit()
    except IntegrityError:  # 2 request đăng ký trùng nhau chạy song song
        db.rollback()
        raise HTTPException(status_code=409, detail="Email hoặc MSSV đã được đăng ký")
    db.refresh(user)
    _send_email_token(sender, user.email, token, "verify")
    return {
        "status": "success",
        "message": "Tài khoản đã tạo. Hãy xác minh email UIT để bắt đầu sử dụng.",
        "data": user,
    }


@app.post("/api/auth/login", response_model=schemas.SessionEnvelope)
def login(
    body: schemas.LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    enforce_rate_limit(db, request, "LOGIN", body.email)
    user = db.scalar(select(models.User).where(models.User.email == body.email))
    # Cùng một thông báo cho "sai email" và "sai mật khẩu" để không lộ email nào đã đăng ký
    if not verify_password(body.password, user.password_hash if user else None):
        raise HTTPException(status_code=401, detail="Email hoặc mật khẩu không đúng")
    if not user.email_verified:
        limited_session = JSONResponse(
            status_code=403,
            content={"detail": "EMAIL_NOT_VERIFIED"},
        )
        _set_access_cookie(limited_session, user)
        return limited_session
    _set_access_cookie(response, user)
    return {"status": "success", "data": {"user_id": user.user_id, "major": user.major}}


@app.post("/api/auth/logout", response_model=schemas.MessageEnvelope)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_authenticated_user),
):
    enforce_rate_limit(db, request, "LOGOUT", str(current_user.user_id))
    current_user.session_version += 1
    db.commit()
    _delete_access_cookie(response)
    return {"status": "success", "message": "Đã đăng xuất thành công."}


@app.post("/api/auth/resend-verification", response_model=schemas.MessageEnvelope, status_code=202)
def resend_email_verification(
    request: Request,
    db: Session = Depends(get_db),
    sender: EmailSender = Depends(get_email_sender),
    current_user: models.User = Depends(get_authenticated_user),
):
    enforce_rate_limit(db, request, "RESEND_VERIFICATION", str(current_user.user_id))
    db.scalar(
        select(models.User.user_id)
        .where(models.User.user_id == current_user.user_id)
        .with_hint(models.User, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    purpose = "change" if current_user.pending_email else "verify"
    target_email = current_user.pending_email or current_user.email
    cooldown = int(os.getenv("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", "60"))
    if cooldown < 1:
        raise RuntimeError("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS must be positive")
    latest = db.scalar(
        select(models.EmailVerificationToken.created_at)
        .where(
            models.EmailVerificationToken.user_id == current_user.user_id,
            models.EmailVerificationToken.purpose == purpose,
            models.EmailVerificationToken.invalidated_at.is_(None),
        )
        .order_by(models.EmailVerificationToken.created_at.desc())
        .limit(1)
    )
    if (
        target_email
        and not (current_user.email_verified and purpose == "verify")
        and (latest is None or latest <= models.utcnow() - timedelta(seconds=cooldown))
    ):
        token = _issue_email_token(db, current_user, target_email, purpose)
        db.commit()
        _send_email_token(sender, target_email, token, purpose)
    return {
        "status": "success",
        "message": "Nếu cần xác minh, email hướng dẫn sẽ được gửi đến địa chỉ phù hợp.",
    }


@app.post("/api/auth/verify-email", response_model=schemas.MessageEnvelope)
def verify_email(
    body: schemas.EmailVerificationRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    token_hash = hashlib.sha256(body.token.encode("ascii")).hexdigest()
    token_for_limit = db.scalar(
        select(models.EmailVerificationToken).where(
            models.EmailVerificationToken.token_hash == token_hash
        )
    )
    account_identity = (
        str(token_for_limit.user_id)
        if token_for_limit is not None
        else token_hash
    )
    enforce_rate_limit(db, request, "VERIFY_EMAIL", account_identity)
    token_record = db.scalar(
        select(models.EmailVerificationToken)
        .where(models.EmailVerificationToken.token_hash == token_hash)
        .with_hint(
            models.EmailVerificationToken,
            "WITH (UPDLOCK, HOLDLOCK)",
            dialect_name="mssql",
        )
    )
    invalid_token = HTTPException(
        status_code=400,
        detail="EMAIL_VERIFICATION_INVALID_OR_EXPIRED",
    )
    now = models.utcnow()
    if (
        token_record is None
        or token_record.consumed_at is not None
        or token_record.invalidated_at is not None
        or token_record.expires_at <= now
    ):
        raise invalid_token

    user = db.get(models.User, token_record.user_id)
    if user is None:
        raise invalid_token
    if token_record.purpose == "verify":
        if user.email_verified or user.email != token_record.target_email:
            raise invalid_token
        user.email_verified_at = now
    elif token_record.purpose == "change":
        if user.pending_email != token_record.target_email:
            raise invalid_token
        email_in_use = db.scalar(
            select(models.User.user_id).where(
                models.User.email == token_record.target_email,
                models.User.user_id != user.user_id,
            )
        )
        if email_in_use is not None:
            raise HTTPException(status_code=409, detail="EMAIL_ALREADY_IN_USE")
        user.email = token_record.target_email
        user.pending_email = None
        user.email_verified_at = now
        user.session_version += 1
    else:
        raise invalid_token

    consumed = db.execute(
        update(models.EmailVerificationToken)
        .where(
            models.EmailVerificationToken.token_id == token_record.token_id,
            models.EmailVerificationToken.consumed_at.is_(None),
            models.EmailVerificationToken.invalidated_at.is_(None),
            models.EmailVerificationToken.expires_at > now,
        )
        .values(consumed_at=now)
    )
    if consumed.rowcount != 1:
        raise invalid_token
    db.execute(
        update(models.EmailVerificationToken)
        .where(
            models.EmailVerificationToken.user_id == user.user_id,
            models.EmailVerificationToken.token_id != token_record.token_id,
            models.EmailVerificationToken.consumed_at.is_(None),
            models.EmailVerificationToken.invalidated_at.is_(None),
        )
        .values(invalidated_at=now)
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="EMAIL_ALREADY_IN_USE")
    return {
        "status": "success",
        "message": "Email đã được xác minh. Hãy đăng nhập để tiếp tục.",
    }


@app.post("/api/users/me/request-email-change", response_model=schemas.MessageEnvelope)
def request_email_change(
    body: schemas.EmailChangeRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    sender: EmailSender = Depends(get_email_sender),
    current_user: models.User = Depends(get_authenticated_user),
):
    enforce_rate_limit(db, request, "EMAIL_CHANGE", str(current_user.user_id))
    db.scalar(
        select(models.User.user_id)
        .where(models.User.user_id == current_user.user_id)
        .with_hint(models.User, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if not verify_password(body.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="Mật khẩu hiện tại không chính xác")
    if body.new_email.split("@", 1)[0] != current_user.student_id:
        raise HTTPException(
            status_code=400,
            detail="Email mới phải trùng MSSV của tài khoản",
        )
    if body.new_email == current_user.email:
        raise HTTPException(status_code=400, detail="Email mới phải khác email hiện tại")
    exists = db.scalar(
        select(models.User.user_id).where(
            models.User.email == body.new_email,
            models.User.user_id != current_user.user_id,
        )
    )
    if exists is not None:
        raise HTTPException(status_code=409, detail="Email đã được sử dụng")
    current_user.pending_email = body.new_email
    current_user.session_version += 1
    token = _issue_email_token(db, current_user, body.new_email, "change")
    db.commit()
    _delete_access_cookie(response)
    _send_email_token(sender, body.new_email, token, "change")
    return {
        "status": "success",
        "message": "Đã gửi liên kết xác minh email mới. Email hiện tại chưa được thay thế.",
    }


@app.get("/api/users/me", response_model=schemas.UserEnvelope)
def read_me(current_user: models.User = Depends(get_current_user)):
    return {"status": "success", "data": current_user}


@app.patch("/api/users/me", response_model=schemas.UserEnvelope)
def update_me(
    body: schemas.UserProfileUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(current_user, field, value)
    current_user.updated_at = models.utcnow()
    db.commit()
    db.refresh(current_user)
    return {"status": "success", "message": "Đã cập nhật hồ sơ cá nhân.", "data": current_user}


@app.put("/api/users/me/favorites/{product_id}", response_model=schemas.MessageEnvelope)
def add_favorite(
    product_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    # SQL Server holds an update/serializable lock through the insert transaction,
    # so seller visibility changes and moderation holds cannot race this saved relation.
    product = db.scalar(
        select(models.Product)
        .where(
            models.Product.product_id == product_id,
            models.Product.status != "Hidden",
            ~select(models.ProductModeration.product_id).where(
                models.ProductModeration.product_id == models.Product.product_id,
                models.ProductModeration.is_held == true(),
            ).exists(),
        )
        .with_hint(models.Product, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if product is None:
        raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại")

    db.add(models.UserFavorite(user_id=current_user.user_id, product_id=product_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # Concurrent duplicate PUT is an idempotent success after the first insert commits.
        existing = db.get(models.UserFavorite, (current_user.user_id, product_id))
        if existing is not None:
            return {"status": "success", "message": "Sản phẩm đã có trong danh sách đã lưu."}
        latest_product = db.get(models.Product, product_id)
        if latest_product is None or latest_product.status == "Hidden":
            raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại")
        raise HTTPException(status_code=409, detail="Không thể lưu sản phẩm do dữ liệu vừa thay đổi")

    return {"status": "success", "message": "Đã lưu sản phẩm."}


@app.delete("/api/users/me/favorites/{product_id}", status_code=204)
def remove_favorite(
    product_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    db.execute(
        delete(models.UserFavorite).where(
            models.UserFavorite.user_id == current_user.user_id,
            models.UserFavorite.product_id == product_id,
        )
    )
    db.commit()
    return Response(status_code=204)


@app.get("/api/users/me/favorites", response_model=schemas.FavoriteListEnvelope)
def list_my_favorites(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    conditions = [models.UserFavorite.user_id == current_user.user_id]
    total = db.scalar(
        select(func.count())
        .select_from(models.UserFavorite)
        .where(*conditions)
    ) or 0
    rows = db.execute(
        select(models.UserFavorite, models.Product, models.User)
        .join(models.Product, models.UserFavorite.product_id == models.Product.product_id)
        .join(models.User, models.Product.seller_id == models.User.user_id)
        .where(*conditions)
        .order_by(
            models.UserFavorite.created_at.desc(),
            models.UserFavorite.product_id.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    data = []
    for favorite, product, seller in rows:
        moderation = db.get(models.ProductModeration, product.product_id)
        hidden = product.status == "Hidden" or (moderation is not None and moderation.is_held)
        data.append(
            {
                "product_id": favorite.product_id,
                "created_at": favorite.created_at,
                "status": "Hidden" if hidden else product.status,
                # Hidden is a tombstone: no title, description, price, condition or seller data.
                "product": None if hidden else {
                    "product_id": product.product_id,
                    "title": product.title,
                    "price": product.price,
                    "condition": product.condition,
                    "status": product.status,
                    "seller": {"user_id": seller.user_id, "full_name": seller.full_name},
                },
            }
        )

    return {
        "status": "success",
        "data": data,
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size),
        },
    }


# ==========================================================================
# PRODUCT REPORT INTAKE (DB-6B)
# ==========================================================================
_PRODUCT_REPORT_LIMIT = 5
_PRODUCT_REPORT_WINDOW = timedelta(hours=24)


@app.post(
    "/api/reports",
    response_model=schemas.ProductReportEnvelope,
    status_code=201,
)
def create_product_report(
    body: schemas.ProductReportCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    now = models.utcnow()

    # Serialize submissions per account on SQL Server so concurrent requests
    # cannot race the rolling 24-hour limit. The lock is held until commit.
    locked_reporter = db.scalar(
        select(models.User)
        .where(models.User.user_id == current_user.user_id)
        .with_hint(models.User, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if locked_reporter is None:
        raise HTTPException(status_code=401, detail="Tài khoản không tồn tại")
    reporter_id = locked_reporter.user_id

    # The public marketplace exposes Available and Sold listings. Hidden,
    # Reserved and missing listings are not eligible report targets.
    product = db.scalar(
        select(models.Product)
        .where(
            models.Product.product_id == body.target_product_id,
            models.Product.status.in_(("Available", "Sold")),
            ~select(models.ProductModeration.product_id).where(
                models.ProductModeration.product_id == models.Product.product_id,
                models.ProductModeration.is_held == true(),
            ).exists(),
        )
        .with_hint(models.Product, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if product is None:
        raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại hoặc không thể báo cáo")
    if product.seller_id == reporter_id:
        raise HTTPException(status_code=400, detail="Bạn không thể báo cáo sản phẩm của chính mình")

    existing_report_id = db.scalar(
        select(models.ProductReport.report_id).where(
            models.ProductReport.reporter_user_id == reporter_id,
            models.ProductReport.target_product_id == body.target_product_id,
            models.ProductReport.status.in_(("Submitted", "InReview", "Escalated")),
        )
    )
    if existing_report_id is not None:
        raise HTTPException(status_code=409, detail="Bạn đã gửi báo cáo đang chờ xử lý cho sản phẩm này")

    cutoff = now - _PRODUCT_REPORT_WINDOW
    recent_count = db.scalar(
        select(func.count())
        .select_from(models.ProductReport)
        .where(
            models.ProductReport.reporter_user_id == reporter_id,
            models.ProductReport.submitted_at >= cutoff,
            models.ProductReport.submitted_at <= now,
        )
    ) or 0
    if recent_count >= _PRODUCT_REPORT_LIMIT:
        raise HTTPException(
            status_code=429,
            detail="Bạn đã đạt giới hạn 5 báo cáo trong 24 giờ. Vui lòng thử lại sau.",
        )

    report = models.ProductReport(
        reporter_user_id=reporter_id,
        target_product_id=body.target_product_id,
        reason_code=body.reason_code,
        description=body.description,
        status="Submitted",
        submitted_at=now,
        updated_at=now,
    )
    db.add(report)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        duplicate = db.scalar(
            select(models.ProductReport.report_id).where(
                models.ProductReport.reporter_user_id == reporter_id,
                models.ProductReport.target_product_id == body.target_product_id,
                models.ProductReport.status.in_(("Submitted", "InReview", "Escalated")),
            )
        )
        if duplicate is not None:
            raise HTTPException(
                status_code=409,
                detail="Bạn đã gửi báo cáo đang chờ xử lý cho sản phẩm này",
            )
        raise HTTPException(
            status_code=409,
            detail="Không thể gửi báo cáo vì dữ liệu vừa thay đổi. Vui lòng thử lại.",
        )

    db.refresh(report)
    # The receipt intentionally excludes reporter identity and the description.
    return {
        "status": "success",
        "message": "Đã tiếp nhận báo cáo. Báo cáo chưa phải là kết luận vi phạm.",
        "data": {
            "report_id": report.report_id,
            "target_product_id": report.target_product_id,
            "reason_code": report.reason_code,
            "status": report.status,
            "submitted_at": report.submitted_at,
        },
    }


# ==========================================================================
# MODERATOR WORKFLOW (DB-6C)
# ==========================================================================
_MODERATION_OPEN_STATES = ("Submitted", "InReview", "Escalated")


def _moderation_report_data(db: Session, report: models.ProductReport) -> dict:
    """Build a moderator-only DTO without reporter identity or account credentials."""
    product = db.get(models.Product, report.target_product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Sản phẩm của báo cáo không còn tồn tại")
    assigned_name = None
    if report.assigned_moderator_user_id is not None:
        assigned = db.get(models.User, report.assigned_moderator_user_id)
        assigned_name = assigned.full_name if assigned is not None else None
    return {
        "report_id": report.report_id,
        "target_product_id": report.target_product_id,
        "reason_code": report.reason_code,
        "description": report.description,
        "status": report.status,
        "submitted_at": report.submitted_at,
        "updated_at": report.updated_at,
        "assigned_moderator_user_id": report.assigned_moderator_user_id,
        "assigned_moderator_name": assigned_name,
        "review_started_at": report.review_started_at,
        "resolved_at": report.resolved_at,
        "resolution_code": report.resolution_code,
        "product": {
            "product_id": product.product_id,
            "title": product.title,
            "description": product.description,
            "price": float(product.price),
            "condition": product.condition,
            "status": product.status,
            "seller_id": product.seller_id,
        },
    }


def _append_moderation_action(
    db: Session,
    *,
    report_id: int,
    actor_user_id: int,
    actor_role_code: str,
    action_code: str,
    from_status: Optional[str],
    to_status: str,
    resolution_code: Optional[str] = None,
    internal_note: Optional[str] = None,
) -> None:
    db.add(
        models.ModerationAction(
            report_id=report_id,
            actor_user_id=actor_user_id,
            actor_role_code=actor_role_code,
            action_code=action_code,
            from_status=from_status,
            to_status=to_status,
            resolution_code=resolution_code,
            internal_note=internal_note,
            occurred_at=models.utcnow(),
        )
    )


def _lock_moderation_report(db: Session, report_id: int) -> models.ProductReport:
    report = db.scalar(
        select(models.ProductReport)
        .where(models.ProductReport.report_id == report_id)
        .with_hint(
            models.ProductReport,
            "WITH (UPDLOCK, HOLDLOCK)",
            dialect_name="mssql",
        )
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Báo cáo không tồn tại")
    return report


@app.get("/api/moderation/reports", response_model=schemas.ModerationQueueEnvelope)
def list_moderation_reports(
    status: Optional[schemas.ModerationReportStatus] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    if status is not None and status not in _MODERATION_OPEN_STATES:
        raise HTTPException(status_code=400, detail="Hàng đợi chỉ hiển thị báo cáo chưa giải quyết")
    conditions = [models.ProductReport.status.in_(_MODERATION_OPEN_STATES)]
    if status is not None:
        conditions.append(models.ProductReport.status == status)
    total = db.scalar(
        select(func.count()).select_from(models.ProductReport).where(*conditions)
    ) or 0
    reports = db.scalars(
        select(models.ProductReport)
        .where(*conditions)
        .order_by(models.ProductReport.submitted_at.asc(), models.ProductReport.report_id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "status": "success",
        "data": [_moderation_report_data(db, report) for report in reports],
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size),
        },
    }


@app.get("/api/moderation/reports/{report_id}", response_model=schemas.ModerationReportEnvelope)
def get_moderation_report(
    report_id: int,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    report = db.get(models.ProductReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Báo cáo không tồn tại")
    data = _moderation_report_data(db, report)
    data["actions"] = db.scalars(
        select(models.ModerationAction)
        .where(models.ModerationAction.report_id == report_id)
        .order_by(models.ModerationAction.occurred_at.asc(), models.ModerationAction.action_id.asc())
    ).all()
    return {"status": "success", "data": data}


@app.post("/api/moderation/reports/{report_id}/claim", response_model=schemas.ModerationReportEnvelope)
def claim_moderation_report(
    report_id: int,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    current_user, role_code = moderator
    report = _lock_moderation_report(db, report_id)
    if report.status not in {"Submitted", "Escalated"} or report.assigned_moderator_user_id is not None:
        raise HTTPException(status_code=409, detail="Báo cáo không còn ở trạng thái có thể nhận")
    if report.status == "Escalated" and role_code != "ADMIN":
        raise HTTPException(status_code=403, detail="Chỉ ADMIN có thể nhận báo cáo đã chuyển cấp")

    previous_status = report.status
    now = models.utcnow()
    report.status = "InReview"
    report.assigned_moderator_user_id = current_user.user_id
    report.review_started_at = now
    report.resolution_code = None
    report.updated_at = now
    _append_moderation_action(
        db,
        report_id=report_id,
        actor_user_id=current_user.user_id,
        actor_role_code=role_code,
        action_code="CLAIMED",
        from_status=previous_status,
        to_status="InReview",
    )
    db.commit()
    db.refresh(report)
    data = _moderation_report_data(db, report)
    data["actions"] = db.scalars(
        select(models.ModerationAction)
        .where(models.ModerationAction.report_id == report_id)
        .order_by(models.ModerationAction.occurred_at.asc(), models.ModerationAction.action_id.asc())
    ).all()
    return {"status": "success", "data": data}


@app.post("/api/moderation/reports/{report_id}/release", response_model=schemas.ModerationReportEnvelope)
def release_moderation_report(
    report_id: int,
    body: schemas.ModerationReleaseRequest,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    current_user, role_code = moderator
    report = _lock_moderation_report(db, report_id)
    if report.status != "InReview":
        raise HTTPException(status_code=409, detail="Chỉ có thể trả báo cáo đang được xem xét về hàng đợi")
    if role_code != "ADMIN" and report.assigned_moderator_user_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Chỉ người đang nhận báo cáo hoặc ADMIN có thể trả báo cáo")

    report.status = "Submitted"
    report.assigned_moderator_user_id = None
    report.review_started_at = None
    report.resolution_code = None
    report.updated_at = models.utcnow()
    _append_moderation_action(
        db,
        report_id=report_id,
        actor_user_id=current_user.user_id,
        actor_role_code=role_code,
        action_code="RELEASED",
        from_status="InReview",
        to_status="Submitted",
        resolution_code=body.reason_code,
        internal_note=body.internal_note,
    )
    db.commit()
    db.refresh(report)
    data = _moderation_report_data(db, report)
    data["actions"] = db.scalars(
        select(models.ModerationAction)
        .where(models.ModerationAction.report_id == report_id)
        .order_by(models.ModerationAction.occurred_at.asc(), models.ModerationAction.action_id.asc())
    ).all()
    return {"status": "success", "data": data}


@app.post("/api/moderation/reports/{report_id}/decision", response_model=schemas.ModerationReportEnvelope)
def decide_moderation_report(
    report_id: int,
    body: schemas.ModerationDecisionRequest,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    current_user, role_code = moderator
    report = _lock_moderation_report(db, report_id)
    if report.status != "InReview" or report.assigned_moderator_user_id != current_user.user_id:
        raise HTTPException(status_code=409, detail="Chỉ người đang nhận báo cáo mới có thể ra quyết định")
    if body.decision == "Escalated" and role_code != "MODERATOR":
        raise HTTPException(status_code=403, detail="ADMIN không thể chuyển tiếp báo cáo lên cùng cấp ADMIN")

    now = models.utcnow()
    previous_status = report.status
    report.status = body.decision
    report.resolution_code = body.resolution_code
    report.updated_at = now
    if body.decision == "Escalated":
        report.assigned_moderator_user_id = None
        report.review_started_at = None
        report.resolved_at = None
    else:
        report.resolved_at = now

    if body.decision == "Actioned":
        product = db.scalar(
            select(models.Product)
            .where(models.Product.product_id == report.target_product_id)
            .with_hint(models.Product, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
        )
        if product is None:
            raise HTTPException(status_code=404, detail="Sản phẩm của báo cáo không còn tồn tại")
        hold = db.get(models.ProductModeration, product.product_id)
        if hold is not None and hold.is_held:
            raise HTTPException(status_code=409, detail="Sản phẩm đang có moderation hold")
        if hold is None:
            hold = models.ProductModeration(
                product_id=product.product_id,
                report_id=report_id,
                is_held=True,
                held_at=now,
                held_by_user_id=current_user.user_id,
            )
            db.add(hold)
        else:
            hold.report_id = report_id
            hold.is_held = True
            hold.held_at = now
            hold.held_by_user_id = current_user.user_id
            hold.released_at = None
            hold.released_by_user_id = None

    action_code = {
        "Dismissed": "DISMISSED",
        "Actioned": "ACTIONED",
        "Escalated": "ESCALATED",
    }[body.decision]
    _append_moderation_action(
        db,
        report_id=report_id,
        actor_user_id=current_user.user_id,
        actor_role_code=role_code,
        action_code=action_code,
        from_status=previous_status,
        to_status=body.decision,
        resolution_code=body.resolution_code,
        internal_note=body.internal_note,
    )
    if body.decision == "Actioned":
        _append_moderation_action(
            db,
            report_id=report_id,
            actor_user_id=current_user.user_id,
            actor_role_code=role_code,
            action_code="HOLD_PLACED",
            from_status="Actioned",
            to_status="Actioned",
            resolution_code="TEMPORARY_LISTING_HOLD",
        )
    db.commit()
    db.refresh(report)
    data = _moderation_report_data(db, report)
    data["actions"] = db.scalars(
        select(models.ModerationAction)
        .where(models.ModerationAction.report_id == report_id)
        .order_by(models.ModerationAction.occurred_at.asc(), models.ModerationAction.action_id.asc())
    ).all()
    return {"status": "success", "data": data}


@app.post(
    "/api/moderation/products/{product_id}/release-hold",
    response_model=schemas.ModerationMessageEnvelope,
)
def release_product_moderation_hold(
    product_id: int,
    body: schemas.ModerationHoldReleaseRequest,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    current_user, role_code = moderator
    product = db.scalar(
        select(models.Product)
        .where(models.Product.product_id == product_id)
        .with_hint(models.Product, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if product is None:
        raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại")
    hold = db.scalar(
        select(models.ProductModeration)
        .where(models.ProductModeration.product_id == product_id)
        .with_hint(models.ProductModeration, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if hold is None or not hold.is_held:
        raise HTTPException(status_code=409, detail="Sản phẩm không có hold đang hoạt động")
    report = db.get(models.ProductReport, hold.report_id)
    if report is None:
        raise HTTPException(status_code=409, detail="Không tìm thấy báo cáo gốc của hold")

    now = models.utcnow()
    hold.is_held = False
    hold.released_at = now
    hold.released_by_user_id = current_user.user_id
    _append_moderation_action(
        db,
        report_id=report.report_id,
        actor_user_id=current_user.user_id,
        actor_role_code=role_code,
        action_code="HOLD_RELEASED",
        from_status="Actioned",
        to_status="Actioned",
        resolution_code="TEMPORARY_LISTING_HOLD",
        internal_note=body.internal_note,
    )
    db.commit()
    return {"status": "success", "message": "Đã gỡ moderation hold; trạng thái giao dịch không thay đổi."}




# ==========================================================================
# ADMIN CONTROLS (DB-6D)
# ==========================================================================
def _admin_user_summary(user: models.User) -> dict:
    return {
        "user_id": user.user_id,
        "student_id": user.student_id,
        "email": user.email,
        "full_name": user.full_name,
        "created_at": user.created_at,
    }


def _admin_role_assignment_data(
    assignment: models.UserRoleAssignment,
    target: models.User,
    granted_by: Optional[models.User],
    revoked_by: Optional[models.User],
) -> dict:
    return {
        "assignment_id": assignment.assignment_id,
        "user": _admin_user_summary(target),
        "role_code": assignment.role_code,
        "granted_at": assignment.granted_at,
        "granted_by_user_id": assignment.granted_by_user_id,
        "granted_by_name": granted_by.full_name if granted_by else None,
        "grant_reason": assignment.grant_reason,
        "revoked_at": assignment.revoked_at,
        "revoked_by_user_id": assignment.revoked_by_user_id,
        "revoked_by_name": revoked_by.full_name if revoked_by else None,
        "revoke_reason": assignment.revoke_reason,
    }


def _admin_role_event_data(
    event: models.UserRoleAssignmentEvent,
    target: models.User,
    actor: models.User,
) -> dict:
    return {
        "event_id": event.event_id,
        "assignment_id": event.assignment_id,
        "target_user": _admin_user_summary(target),
        "role_code": event.role_code,
        "actor_user_id": event.actor_user_id,
        "actor_name": actor.full_name,
        "actor_role_code": event.actor_role_code,
        "event_code": event.event_code,
        "reason": event.reason,
        "occurred_at": event.occurred_at,
    }


def _lock_admin_actor_role(db: Session, current_admin: models.User) -> models.Role:
    """Serialize role-management mutations and re-check authority under SQL locks."""
    admin_role = db.scalar(
        select(models.Role)
        .where(models.Role.role_code == "ADMIN")
        .with_hint(models.Role, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if admin_role is None:
        raise HTTPException(status_code=403, detail="Vai trò ADMIN chưa được khởi tạo")
    active_assignment = db.scalar(
        select(models.UserRoleAssignment)
        .where(
            models.UserRoleAssignment.user_id == current_admin.user_id,
            models.UserRoleAssignment.role_code == "ADMIN",
            models.UserRoleAssignment.revoked_at.is_(None),
        )
        .with_hint(models.UserRoleAssignment, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if active_assignment is None:
        raise HTTPException(status_code=403, detail="Quyền ADMIN đã bị thu hồi")
    return admin_role


@app.get("/api/users/me/permissions", response_model=schemas.MyPermissionsEnvelope)
def get_my_permissions(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    role_codes = db.scalars(
        select(models.UserRoleAssignment.role_code).where(
            models.UserRoleAssignment.user_id == current_user.user_id,
            models.UserRoleAssignment.revoked_at.is_(None),
        )
    ).all()
    return {
        "status": "success",
        "data": {"role_codes": sorted(set(role_codes))},
    }


@app.get("/api/admin/users", response_model=schemas.AdminUserListEnvelope)
def search_admin_users(
    q: str = Query(..., min_length=2, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(require_admin),
):
    term = q.strip()
    if len(term) < 2:
        raise HTTPException(status_code=422, detail="Từ khóa tìm kiếm phải có ít nhất 2 ký tự")
    conditions = [
        or_(
            models.User.full_name.contains(term, autoescape=True),
            models.User.student_id.contains(term, autoescape=True),
            models.User.email.contains(term, autoescape=True),
        )
    ]
    total = db.scalar(
        select(func.count()).select_from(models.User).where(*conditions)
    ) or 0
    users = db.scalars(
        select(models.User)
        .where(*conditions)
        .order_by(models.User.full_name.asc(), models.User.user_id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "status": "success",
        "data": [_admin_user_summary(user) for user in users],
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size),
        },
    }


@app.get("/api/admin/role-assignments", response_model=schemas.AdminRoleAssignmentListEnvelope)
def list_admin_role_assignments(
    user_id: Optional[int] = Query(None, ge=1),
    role_code: Optional[schemas.AdminRoleCode] = None,
    include_revoked: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(require_admin),
):
    grant_actor = aliased(models.User)
    revoke_actor = aliased(models.User)
    conditions = []
    if user_id is not None:
        conditions.append(models.UserRoleAssignment.user_id == user_id)
    if role_code is not None:
        conditions.append(models.UserRoleAssignment.role_code == role_code)
    if not include_revoked:
        conditions.append(models.UserRoleAssignment.revoked_at.is_(None))

    total = db.scalar(
        select(func.count())
        .select_from(models.UserRoleAssignment)
        .where(*conditions)
    ) or 0
    rows = db.execute(
        select(models.UserRoleAssignment, models.User, grant_actor, revoke_actor)
        .join(models.User, models.UserRoleAssignment.user_id == models.User.user_id)
        .outerjoin(grant_actor, models.UserRoleAssignment.granted_by_user_id == grant_actor.user_id)
        .outerjoin(revoke_actor, models.UserRoleAssignment.revoked_by_user_id == revoke_actor.user_id)
        .where(*conditions)
        .order_by(
            models.UserRoleAssignment.granted_at.desc(),
            models.UserRoleAssignment.assignment_id.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "status": "success",
        "data": [
            _admin_role_assignment_data(assignment, target, granted_by, revoked_by)
            for assignment, target, granted_by, revoked_by in rows
        ],
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size),
        },
    }


@app.get("/api/admin/role-events", response_model=schemas.AdminRoleAssignmentEventListEnvelope)
def list_admin_role_events(
    user_id: Optional[int] = Query(None, ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(require_admin),
):
    target_user = aliased(models.User)
    actor_user = aliased(models.User)
    conditions = []
    if user_id is not None:
        conditions.append(models.UserRoleAssignmentEvent.target_user_id == user_id)
    total = db.scalar(
        select(func.count())
        .select_from(models.UserRoleAssignmentEvent)
        .where(*conditions)
    ) or 0
    rows = db.execute(
        select(models.UserRoleAssignmentEvent, target_user, actor_user)
        .join(target_user, models.UserRoleAssignmentEvent.target_user_id == target_user.user_id)
        .join(actor_user, models.UserRoleAssignmentEvent.actor_user_id == actor_user.user_id)
        .where(*conditions)
        .order_by(
            models.UserRoleAssignmentEvent.occurred_at.desc(),
            models.UserRoleAssignmentEvent.event_id.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "status": "success",
        "data": [
            _admin_role_event_data(event, target, actor)
            for event, target, actor in rows
        ],
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size),
        },
    }


@app.post("/api/admin/users/{user_id}/roles", response_model=schemas.AdminRoleAssignmentEnvelope, status_code=201)
def grant_admin_managed_role(
    user_id: int,
    body: schemas.AdminRoleGrantRequest,
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(require_admin),
):
    _lock_admin_actor_role(db, current_admin)
    if user_id == current_admin.user_id:
        raise HTTPException(status_code=400, detail="ADMIN không thể tự thay đổi quyền của chính mình")

    target = db.scalar(
        select(models.User)
        .where(models.User.user_id == user_id)
        .with_hint(models.User, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if target is None:
        raise HTTPException(status_code=404, detail="Tài khoản không tồn tại")
    role = db.scalar(
        select(models.Role)
        .where(models.Role.role_code == body.role_code)
        .with_hint(models.Role, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if role is None:
        raise HTTPException(status_code=409, detail="Vai trò chưa được khởi tạo trong database")

    active = db.scalar(
        select(models.UserRoleAssignment.assignment_id)
        .where(
            models.UserRoleAssignment.user_id == user_id,
            models.UserRoleAssignment.role_code == body.role_code,
            models.UserRoleAssignment.revoked_at.is_(None),
        )
        .with_hint(models.UserRoleAssignment, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if active is not None:
        raise HTTPException(status_code=409, detail="Tài khoản đã có vai trò đang hoạt động")

    now = models.utcnow()
    assignment = models.UserRoleAssignment(
        user_id=user_id,
        role_code=body.role_code,
        granted_at=now,
        granted_by_user_id=current_admin.user_id,
        grant_reason=body.reason,
    )
    db.add(assignment)
    try:
        db.flush()
        db.add(
            models.UserRoleAssignmentEvent(
                assignment_id=assignment.assignment_id,
                target_user_id=user_id,
                role_code=body.role_code,
                actor_user_id=current_admin.user_id,
                actor_role_code="ADMIN",
                event_code="GRANTED",
                reason=body.reason,
                occurred_at=now,
            )
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Vai trò vừa được thay đổi bởi một yêu cầu khác")
    db.refresh(assignment)
    return {
        "status": "success",
        "data": _admin_role_assignment_data(assignment, target, current_admin, None),
    }


@app.post("/api/admin/role-assignments/{assignment_id}/revoke", response_model=schemas.AdminRoleAssignmentEnvelope)
def revoke_admin_managed_role(
    assignment_id: int,
    body: schemas.AdminRoleRevokeRequest,
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(require_admin),
):
    _lock_admin_actor_role(db, current_admin)
    assignment_preview = db.get(models.UserRoleAssignment, assignment_id)
    if assignment_preview is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi phân quyền")
    role = db.scalar(
        select(models.Role)
        .where(models.Role.role_code == assignment_preview.role_code)
        .with_hint(models.Role, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if role is None:
        raise HTTPException(status_code=409, detail="Vai trò không còn tồn tại")
    assignment = db.scalar(
        select(models.UserRoleAssignment)
        .where(models.UserRoleAssignment.assignment_id == assignment_id)
        .with_hint(models.UserRoleAssignment, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if assignment is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi phân quyền")
    if assignment.user_id == current_admin.user_id:
        raise HTTPException(status_code=400, detail="ADMIN không thể tự thu hồi quyền của chính mình")
    if assignment.revoked_at is not None:
        raise HTTPException(status_code=409, detail="Vai trò này đã được thu hồi")

    if assignment.role_code == "ADMIN":
        active_admin_count = db.scalar(
            select(func.count())
            .select_from(models.UserRoleAssignment)
            .where(
                models.UserRoleAssignment.role_code == "ADMIN",
                models.UserRoleAssignment.revoked_at.is_(None),
            )
        ) or 0
        if active_admin_count <= 1:
            raise HTTPException(status_code=409, detail="Không thể thu hồi ADMIN cuối cùng")

    now = models.utcnow()
    assignment.revoked_at = now
    assignment.revoked_by_user_id = current_admin.user_id
    assignment.revoke_reason = body.reason
    db.add(
        models.UserRoleAssignmentEvent(
            assignment_id=assignment.assignment_id,
            target_user_id=assignment.user_id,
            role_code=assignment.role_code,
            actor_user_id=current_admin.user_id,
            actor_role_code="ADMIN",
            event_code="REVOKED",
            reason=body.reason,
            occurred_at=now,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Không thể thu hồi vai trò vì dữ liệu vừa thay đổi")
    db.refresh(assignment)
    target = db.get(models.User, assignment.user_id)
    granted_by = db.get(models.User, assignment.granted_by_user_id) if assignment.granted_by_user_id else None
    revoked_by = db.get(models.User, assignment.revoked_by_user_id) if assignment.revoked_by_user_id else None
    return {
        "status": "success",
        "data": _admin_role_assignment_data(assignment, target, granted_by, revoked_by),
    }


@app.post("/api/users/me/change-password", response_model=schemas.MessageEnvelope)
def change_my_password(
    body: schemas.ChangePasswordRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    enforce_rate_limit(db, request, "CHANGE_PASSWORD", str(current_user.user_id))
    if not verify_password(body.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="Mật khẩu hiện tại không chính xác")

    current_user.password_hash = hash_password(body.new_password)
    current_user.session_version += 1
    current_user.updated_at = models.utcnow()
    db.commit()
    _delete_access_cookie(response)
    return {"status": "success", "message": "Đã đổi mật khẩu thành công."}


# ==========================================================================
# 2. DANH MỤC & SẢN PHẨM
# ==========================================================================
MAX_PRODUCT_MEDIA = 8
MAX_MEDIA_FILE_BYTES = 10 * 1024 * 1024
MAX_MEDIA_DIMENSION = 8000
MAX_MEDIA_PIXELS = 40_000_000


def get_media_storage() -> MediaStorage:
    return create_media_storage()


def _clean_image(payload: bytes) -> tuple[bytes, str, int, int]:
    if len(payload) > MAX_MEDIA_FILE_BYTES:
        raise HTTPException(status_code=413, detail="Ảnh vượt quá dung lượng 10 MiB")
    try:
        Image.MAX_IMAGE_PIXELS = MAX_MEDIA_PIXELS
        with Image.open(io.BytesIO(payload)) as source:
            source.verify()
        with Image.open(io.BytesIO(payload)) as source:
            actual_format = source.format
            source = ImageOps.exif_transpose(source)
            width, height = source.size
            if width > MAX_MEDIA_DIMENSION or height > MAX_MEDIA_DIMENSION:
                raise HTTPException(status_code=422, detail="Chiều dài hoặc rộng ảnh vượt 8000 pixels")
            if width * height > MAX_MEDIA_PIXELS:
                raise HTTPException(status_code=422, detail="Ảnh vượt quá 40 megapixels")
            if actual_format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=415, detail="Chỉ chấp nhận JPEG, PNG hoặc WebP")
            if actual_format == "JPEG":
                cleaned = source.convert("RGB")
                mime = "image/jpeg"
                output_format = "JPEG"
            elif actual_format == "PNG":
                cleaned = source.convert("RGBA")
                mime = "image/png"
                output_format = "PNG"
            else:
                cleaned = source.convert("RGBA")
                mime = "image/webp"
                output_format = "WEBP"
            buffer = io.BytesIO()
            cleaned.save(buffer, format=output_format)
            cleaned_payload = buffer.getvalue()
            if len(cleaned_payload) > MAX_MEDIA_FILE_BYTES:
                raise HTTPException(status_code=413, detail="Ảnh vượt quá dung lượng 10 MiB")
            return cleaned_payload, mime, width, height
    except HTTPException:
        raise
    except (OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="Tệp không phải ảnh hợp lệ")


def _active_media(db: Session, product_id: int) -> list[models.ProductMedia]:
    return db.scalars(
        select(models.ProductMedia)
        .where(
            models.ProductMedia.product_id == product_id,
            models.ProductMedia.lifecycle == "Active",
        )
        .order_by(
            models.ProductMedia.sort_order.asc(),
            models.ProductMedia.media_id.asc(),
        )
    ).all()


def _media_data(
    db: Session,
    media: models.ProductMedia,
    storage: MediaStorage,
) -> dict:
    return {
        "media_id": media.media_id,
        "url": storage.create_read_url(media.object_key),
        "content_type": media.content_type,
        "size_bytes": media.size_bytes,
        "width": media.width,
        "height": media.height,
        "sort_order": media.sort_order,
        "is_cover": media.is_cover,
        "alt_text": media.alt_text,
    }


def _product_data(
    db: Session,
    product: models.Product,
    storage: MediaStorage,
) -> dict:
    seller = product.seller
    data = {
        "product_id": product.product_id,
        "category_id": product.category_id,
        "title": product.title,
        "description": product.description,
        "price": float(product.price),
        "condition": product.condition,
        "status": product.status,
        "created_at": product.created_at,
        "seller": {
            "user_id": seller.user_id,
            "full_name": seller.full_name,
        },
        "media": [
            _media_data(db, media, storage)
            for media in _active_media(db, product.product_id)
        ],
    }
    if hasattr(product, "moderation") and product.moderation is not None:
        data["moderation_status"] = "Held" if product.moderation.is_held else None
    return data


def _lock_media_product(
    db: Session,
    product_id: int,
    current_user: models.User,
) -> models.Product:
    product = db.scalar(
        select(models.Product)
        .where(models.Product.product_id == product_id)
        .with_hint(models.Product, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if product is None:
        raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại")
    if product.seller_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Chỉ người bán sở hữu sản phẩm mới quản lý được ảnh")
    if product.status != "Available":
        raise HTTPException(status_code=409, detail="Không thể sửa ảnh khi sản phẩm không còn đang mở bán")
    moderation = db.get(models.ProductModeration, product.product_id)
    if moderation is not None and moderation.is_held:
        raise HTTPException(status_code=409, detail="Không thể sửa ảnh khi sản phẩm đang bị giữ")
    open_transaction = db.scalar(
        select(models.Transaction.transaction_id).where(
            models.Transaction.product_id == product.product_id,
            models.Transaction.status.in_(("Pending", "Accepted")),
        )
    )
    if open_transaction is not None:
        raise HTTPException(status_code=409, detail="Không thể sửa ảnh khi có giao dịch đang mở")
    return product


@app.get("/api/categories", response_model=schemas.CategoryListEnvelope)
def list_categories(db: Session = Depends(get_db)):
    rows = db.scalars(select(models.Category).order_by(models.Category.category_id)).all()
    return {"status": "success", "data": rows}


@app.get("/api/products", response_model=schemas.ProductListEnvelope)
def list_products(
    category_id: Optional[int] = Query(None, ge=1),
    status: schemas.ProductStatus = "Available",
    q: Optional[str] = Query(None, max_length=100, description="Tìm theo tiêu đề"),
    condition: Optional[schemas.Condition] = None,
    min_price: Optional[Decimal] = Query(
        None, ge=0, le=schemas.MAX_PRICE, max_digits=10, decimal_places=2
    ),
    max_price: Optional[Decimal] = Query(
        None, ge=0, le=schemas.MAX_PRICE, max_digits=10, decimal_places=2
    ),
    sort: schemas.ProductSort = "newest",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    if status != "Available":  # chỉ tin sẵn sàng mới được xuất hiện trong chợ công khai
        raise HTTPException(status_code=400, detail="Chợ công khai chỉ liệt kê sản phẩm đang Available")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(status_code=422, detail="Giá tối thiểu không được lớn hơn giá tối đa")

    conditions = [
        models.Product.status == status,
        ~select(models.ProductModeration.product_id).where(
            models.ProductModeration.product_id == models.Product.product_id,
            models.ProductModeration.is_held == true(),
        ).exists(),
    ]
    if category_id is not None:
        conditions.append(models.Product.category_id == category_id)
    if q and q.strip():
        conditions.append(models.Product.title.contains(q.strip(), autoescape=True))
    if condition is not None:
        conditions.append(models.Product.condition == condition)
    if min_price is not None:
        conditions.append(models.Product.price >= min_price)
    if max_price is not None:
        conditions.append(models.Product.price <= max_price)

    order_by = {
        "newest": (models.Product.created_at.desc(), models.Product.product_id.desc()),
        "price_asc": (
            models.Product.price.asc(),
            models.Product.created_at.desc(),
            models.Product.product_id.desc(),
        ),
        "price_desc": (
            models.Product.price.desc(),
            models.Product.created_at.desc(),
            models.Product.product_id.desc(),
        ),
    }[sort]

    total = db.scalar(select(func.count()).select_from(models.Product).where(*conditions)) or 0
    rows = db.scalars(
        select(models.Product)
        .options(joinedload(models.Product.seller))
        .where(*conditions)
        .order_by(*order_by)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    storage = get_media_storage()
    return {
        "status": "success",
        "data": [_product_data(db, row, storage) for row in rows],
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size),
        },
    }


@app.post("/api/products", response_model=schemas.ProductCreatedEnvelope, status_code=201)
def create_product(
    body: schemas.ProductCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    if db.get(models.Category, body.category_id) is None:
        raise HTTPException(status_code=404, detail="Danh mục không tồn tại")

    product = models.Product(
        seller_id=current_user.user_id,  # lấy từ token, không tin client
        category_id=body.category_id,
        title=body.title,
        description=body.description,
        price=body.price,
        condition=body.condition,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return {
        "status": "success",
        "message": "Product listed successfully",
        "data": {"product_id": product.product_id},
    }


@app.post("/api/products/{product_id}/media", response_model=schemas.ProductMediaEnvelope)
async def upload_product_media(
    product_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
    storage: MediaStorage = Depends(get_media_storage),
):
    _lock_media_product(db, product_id, current_user)
    active = _active_media(db, product_id)
    if len(active) >= MAX_PRODUCT_MEDIA:
        raise HTTPException(status_code=409, detail="Sản phẩm đã đạt tối đa 8 ảnh")

    payload = await file.read(MAX_MEDIA_FILE_BYTES + 1)
    cleaned_payload, content_type, width, height = _clean_image(payload)
    extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[content_type]
    object_key = f"products/{product_id}/{uuid.uuid4().hex}.{extension}"

    try:
        storage.put_bytes(object_key, cleaned_payload, content_type)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Không thể lưu ảnh trên storage") from exc

    has_cover = not any(item.is_cover for item in active)
    next_order = (max((item.sort_order for item in active), default=-1) + 1)
    record = models.ProductMedia(
        product_id=product_id,
        uploader_user_id=current_user.user_id,
        object_key=object_key,
        content_type=content_type,
        size_bytes=len(cleaned_payload),
        width=width,
        height=height,
        sort_order=next_order,
        is_cover=has_cover,
        lifecycle="Active",
        alt_text=None,
        created_at=models.utcnow(),
    )
    db.add(record)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        try:
            storage.delete(object_key)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail="Không thể lưu metadata ảnh")
    db.refresh(record)
    return {
        "status": "success",
        "message": "Đã tải ảnh sản phẩm.",
        "data": _media_data(db, record, storage),
    }


@app.patch("/api/products/{product_id}/media/order")
def reorder_product_media(
    product_id: int,
    body: schemas.ProductMediaOrderRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _lock_media_product(db, product_id, current_user)
    active = _active_media(db, product_id)
    active_ids = [item.media_id for item in active]
    requested = body.media_ids
    if len(requested) != len(set(requested)):
        raise HTTPException(status_code=422, detail="Danh sách ảnh chứa media ID trùng lặp")
    if set(requested) != set(active_ids) or len(requested) != len(active_ids):
        raise HTTPException(status_code=422, detail="Danh sách ảnh phải chứa đủ media ID đang hoạt động")

    for index, media_id in enumerate(requested):
        media = db.get(models.ProductMedia, media_id)
        if media is None or media.product_id != product_id:
            raise HTTPException(status_code=422, detail="Media ID không thuộc sản phẩm")
        media.sort_order = -(index + 1)
    db.flush()
    for index, media_id in enumerate(requested):
        db.get(models.ProductMedia, media_id).sort_order = index
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return {"status": "success", "message": "Đã cập nhật thứ tự ảnh.", "data": {"media_ids": requested}}


@app.patch("/api/products/{product_id}/media/{media_id}/cover")
def set_product_media_cover(
    product_id: int,
    media_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _lock_media_product(db, product_id, current_user)
    target = db.get(models.ProductMedia, media_id)
    if target is None or target.product_id != product_id or target.lifecycle != "Active":
        raise HTTPException(status_code=404, detail="Ảnh không thuộc sản phẩm")
    for media in _active_media(db, product_id):
        media.is_cover = media.media_id == media_id
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(target)
    storage = get_media_storage()
    return {
        "status": "success",
        "message": "Đã đặt ảnh đại diện.",
        "data": _media_data(db, target, storage),
    }


@app.delete("/api/products/{product_id}/media/{media_id}")
def delete_product_media(
    product_id: int,
    media_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
    storage: MediaStorage = Depends(get_media_storage),
):
    _lock_media_product(db, product_id, current_user)
    target = db.get(models.ProductMedia, media_id)
    if target is None or target.product_id != product_id or target.lifecycle != "Active":
        raise HTTPException(status_code=404, detail="Ảnh không thuộc sản phẩm")
    was_cover = target.is_cover
    target.lifecycle = "PendingDeletion"
    target.is_cover = False
    remaining = [
        media for media in _active_media(db, product_id)
        if media.media_id != media_id
    ]
    remaining = sorted(remaining, key=lambda item: (item.sort_order, item.media_id))
    for index, media in enumerate(remaining):
        media.sort_order = -(index + 1)
    db.flush()
    for index, media in enumerate(remaining):
        media.sort_order = index
    if was_cover and remaining:
        remaining.sort(key=lambda item: item.sort_order)
        remaining[0].is_cover = True
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise

    try:
        storage.delete(target.object_key)
        target.lifecycle = "Deleted"
        db.commit()
    except Exception:
        db.rollback()
    return {"status": "success", "message": "Đã xóa ảnh sản phẩm.", "data": None}


@app.get("/api/media/local/{storage_key:path}")
def read_local_product_media(
    storage_key: str,
    db: Session = Depends(get_db),
):
    storage = get_media_storage()
    if not isinstance(storage, LocalFileMediaStorage):
        raise HTTPException(status_code=404, detail="Local media storage không được cấu hình")
    media = db.scalar(
        select(models.ProductMedia).where(
            models.ProductMedia.object_key == storage_key,
            models.ProductMedia.lifecycle == "Active",
        )
    )
    if media is None:
        raise HTTPException(status_code=404, detail="Ảnh không tồn tại")
    try:
        return Response(
            content=storage.read_bytes(storage_key),
            media_type=media.content_type,
            headers={"Cache-Control": "private, max-age=900"},
        )
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Ảnh không tồn tại")


@app.get("/api/products/mine", response_model=schemas.ProductHistoryListEnvelope)
def list_my_products(
    status: Optional[schemas.ProductStatus] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    conditions = [models.Product.seller_id == current_user.user_id]
    if status is not None:
        conditions.append(models.Product.status == status)
    total = db.scalar(select(func.count()).select_from(models.Product).where(*conditions)) or 0
    rows = db.scalars(
        select(models.Product)
        .options(joinedload(models.Product.seller), joinedload(models.Product.moderation))
        .where(*conditions)
        .order_by(models.Product.created_at.desc(), models.Product.product_id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    storage = get_media_storage()
    return {
        "status": "success",
        "data": [_product_data(db, row, storage) for row in rows],
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size),
        },
    }


@app.get("/api/products/{product_id}", response_model=schemas.ProductEnvelope)
def get_product(product_id: int, db: Session = Depends(get_db)):
    product = db.scalar(
        select(models.Product)
        .options(joinedload(models.Product.seller))
        .where(
            models.Product.product_id == product_id,
            ~select(models.ProductModeration.product_id).where(
                models.ProductModeration.product_id == models.Product.product_id,
                models.ProductModeration.is_held == true(),
            ).exists(),
        )
    )
    if product is None or product.status == "Hidden":
        raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại")
    return {"status": "success", "data": _product_data(db, product, get_media_storage())}


@app.get("/api/users/{user_id}/reviews", response_model=schemas.ReviewListEnvelope)
def list_user_reviews(user_id: int, db: Session = Depends(get_db)):
    if db.get(models.User, user_id) is None:
        raise HTTPException(status_code=404, detail="Người dùng không tồn tại")
    return {"status": "success", "data": _review_history(db, user_id)}


def _public_review_visibility_condition():
    return ~select(models.ReviewModeration.review_id).where(
        models.ReviewModeration.review_id == models.Review.review_id,
        models.ReviewModeration.status == "Hidden",
    ).exists()


def _review_history(db: Session, user_id: int) -> list[dict]:
    reviewer_user = aliased(models.User)
    reviewee_user = aliased(models.User)
    rows = db.execute(
        select(
            models.Review,
            reviewer_user,
            reviewee_user,
            models.Product,
        )
        .join(reviewer_user, models.Review.reviewer_id == reviewer_user.user_id)
        .join(reviewee_user, models.Review.reviewee_id == reviewee_user.user_id)
        .join(
            models.Transaction,
            models.Review.transaction_id == models.Transaction.transaction_id,
        )
        .join(models.Product, models.Transaction.product_id == models.Product.product_id)
        .where(
            or_(
                models.Review.reviewee_id == user_id,
                models.Review.reviewer_id == user_id,
            ),
            models.Transaction.status == "Completed",
            _public_review_visibility_condition(),
        )
        .order_by(models.Review.created_at.desc(), models.Review.review_id.desc())
    ).all()
    data = []
    for review, reviewer, reviewee, product in rows:
        direction = "sent" if review.reviewer_id == user_id else "received"
        counterparty = reviewee if direction == "sent" else reviewer
        data.append(
            {
            "review_id": review.review_id,
            "transaction_id": review.transaction_id,
            "reviewer_id": review.reviewer_id,
            "reviewee_id": review.reviewee_id,
            "rating": review.rating,
            "comment": review.comment,
            "created_at": review.created_at,
            "updated_at": review.updated_at,
            "reviewer": {
                "user_id": reviewer.user_id,
                "full_name": reviewer.full_name,
            },
            "direction": direction,
            "counterparty": {
                "user_id": counterparty.user_id,
                "full_name": counterparty.full_name,
            },
            "product_title": product.title,
            }
        )
    return data


def _qualifying_seller_reviews_statement(user_id: int):
    historical_seller_id = _historical_seller_expression()
    return (
        select(models.Review)
        .join(
            models.Transaction,
            models.Review.transaction_id == models.Transaction.transaction_id,
        )
        .join(models.Product, models.Transaction.product_id == models.Product.product_id)
        .where(
            models.Transaction.status == "Completed",
            models.Review.reviewer_id == models.Transaction.buyer_id,
            models.Review.reviewee_id == user_id,
            historical_seller_id == user_id,
            _public_review_visibility_condition(),
        )
    )


def _compute_reputation(db: Session, user_id: int) -> dict[str, object]:
    total_sales = db.scalar(
        select(func.count(models.Transaction.transaction_id))
        .join(models.Product, models.Transaction.product_id == models.Product.product_id)
        .where(models.Product.seller_id == user_id)
    ) or 0
    completed_sales = db.scalar(
        select(func.count(models.Transaction.transaction_id))
        .join(models.Product, models.Transaction.product_id == models.Product.product_id)
        .where(
            models.Product.seller_id == user_id,
            models.Transaction.status == "Completed",
        )
    ) or 0
    qualifying_reviews = _qualifying_seller_reviews_statement(user_id).subquery()
    review_count = (
        db.scalar(select(func.count()).select_from(qualifying_reviews)) or 0
    )
    average_rating = db.scalar(
        select(func.avg(qualifying_reviews.c.rating))
    )
    score = round(float(average_rating), 1) if average_rating is not None else None
    distribution = {str(rating): 0 for rating in range(1, 6)}
    for rating, count in db.execute(
        select(
            qualifying_reviews.c.rating,
            func.count(),
        ).group_by(qualifying_reviews.c.rating)
    ).all():
        distribution[str(rating)] = int(count)
    label = (
        "Chưa có đánh giá"
        if score is None
        else f"{score:.1f}/5 từ {review_count} đánh giá"
    )
    return {
        "user_id": user_id,
        "score": score,
        "review_count": review_count,
        "rating_distribution": distribution,
        "completed_sales": completed_sales,
        "total_sales": total_sales,
        "label": label,
    }


@app.get("/api/users/{user_id}/reputation", response_model=schemas.SellerReputationEnvelope)
def get_seller_reputation(user_id: int, db: Session = Depends(get_db)):
    if db.get(models.User, user_id) is None:
        raise HTTPException(status_code=404, detail="Người dùng không tồn tại")
    return {"status": "success", "data": _compute_reputation(db, user_id)}


@app.get("/api/users/{user_id}/public-profile", response_model=schemas.PublicProfileEnvelope)
def get_public_profile(user_id: int, db: Session = Depends(get_db)):
    user = db.get(models.User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Người dùng không tồn tại")

    reputation = _compute_reputation(db, user_id)
    return {
        "status": "success",
        "data": {
            "user_id": user.user_id,
            "full_name": user.full_name,
            "major": user.major,
            "created_at": user.created_at,
            "score": reputation["score"],
            "review_count": reputation["review_count"],
            "completed_sales": reputation["completed_sales"],
            "label": reputation["label"],
        },
    }


@app.get("/api/users/{user_id}/products", response_model=schemas.ProductListEnvelope)
def list_public_user_products(
    user_id: int,
    status: Optional[schemas.PublicProductStatus] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    if db.get(models.User, user_id) is None:
        raise HTTPException(status_code=404, detail="Người dùng không tồn tại")

    conditions = [
        models.Product.seller_id == user_id,
        models.Product.status.in_(("Available", "Sold")),
        ~select(models.ProductModeration.product_id).where(
            models.ProductModeration.product_id == models.Product.product_id,
            models.ProductModeration.is_held == true(),
        ).exists(),
    ]
    if status is not None:
        conditions.append(models.Product.status == status)

    total = db.scalar(
        select(func.count()).select_from(models.Product).where(*conditions)
    ) or 0
    rows = db.scalars(
        select(models.Product)
        .options(joinedload(models.Product.seller), joinedload(models.Product.moderation))
        .where(*conditions)
        .order_by(models.Product.created_at.desc(), models.Product.product_id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    storage = get_media_storage()
    return {
        "status": "success",
        "data": [_product_data(db, row, storage) for row in rows],
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size),
        },
    }


@app.patch("/api/products/{product_id}", response_model=schemas.ProductEnvelope)
def update_product(
    product_id: int,
    body: schemas.ProductUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    product = db.scalar(
        select(models.Product)
        .options(joinedload(models.Product.seller), joinedload(models.Product.moderation))
        .where(
            models.Product.product_id == product_id,
            models.Product.seller_id == current_user.user_id,
        )
        .with_hint(models.Product, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if product is None:
        raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại")
    if product.moderation is not None and product.moderation.is_held:
        raise HTTPException(status_code=409, detail="Sản phẩm đang bị tạm ẩn để kiểm duyệt; bạn chưa thể chỉnh sửa")
    if product.status in {"Reserved", "Sold"}:
        raise HTTPException(status_code=409, detail="Không thể chỉnh sửa sản phẩm đang được giữ chỗ hoặc đã bán")
    if body.category_id is not None and db.get(models.Category, body.category_id) is None:
        raise HTTPException(status_code=404, detail="Danh mục không tồn tại")

    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(product, field, value)
    db.commit()
    db.refresh(product)
    return {"status": "success", "data": _product_data(db, product, get_media_storage())}


# ==========================================================================
# 3. GIAO DỊCH (quy trình yêu cầu mua và xác nhận hai bên)
# ==========================================================================
@app.post("/api/transactions", response_model=schemas.TransactionEnvelope, status_code=201)
def create_transaction(
    body: schemas.TransactionCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    product = db.scalar(
        select(models.Product)
        .where(models.Product.product_id == body.product_id)
        .with_hint(models.Product, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if product is None or product.status == "Hidden":
        raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại")
    moderation = db.get(models.ProductModeration, body.product_id)
    if moderation is not None and moderation.is_held:
        raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại")
    if product.seller_id == current_user.user_id:
        raise HTTPException(status_code=400, detail="Bạn không thể mua sản phẩm của chính mình")
    if product.status != "Available":
        raise HTTPException(status_code=409, detail="Sản phẩm đã được giữ chỗ hoặc không còn khả dụng")
    if body.amount > product.price:
        raise HTTPException(status_code=400, detail="Giá đề nghị không được cao hơn giá niêm yết")

    # Chỉ một request được phép giữ chỗ Available -> Reserved; so khớp cả giá hiện tại.
    claimed = db.execute(
        update(models.Product)
        .where(
            models.Product.product_id == body.product_id,
            models.Product.status == "Available",
            models.Product.price == product.price,
        )
        .values(status="Reserved", updated_at=models.utcnow()),
        execution_options={"synchronize_session": False},
    )
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Sản phẩm vừa thay đổi hoặc đã được người khác giữ chỗ")

    transaction = models.Transaction(
        product_id=body.product_id,
        buyer_id=current_user.user_id,
        amount=body.amount,
        status="Pending",
    )
    db.add(transaction)
    try:
        db.flush()
        _record_transaction_event(
            db,
            transaction_id=transaction.transaction_id,
            actor_user_id=current_user.user_id,
            event_type="REQUEST_CREATED",
            from_status=None,
            to_status="Pending",
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Sản phẩm này đã có yêu cầu mua đang hoạt động")
    db.refresh(transaction)
    return {
        "status": "success",
        "message": "Đã gửi yêu cầu mua. Sản phẩm đang được giữ chỗ chờ người bán phản hồi.",
        "data": transaction,
    }


def _record_transaction_event(
    db: Session,
    *,
    transaction_id: int,
    actor_user_id: Optional[int],
    event_type: str,
    from_status: Optional[str],
    to_status: str,
    occurred_at=None,
) -> None:
    """Stage one immutable event in the current business transaction."""
    db.add(
        models.TransactionEvent(
            transaction_id=transaction_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            from_status=from_status,
            to_status=to_status,
            occurred_at=occurred_at or models.utcnow(),
        )
    )


def _get_transaction_context(db: Session, transaction_id: int):
    row = db.execute(
        select(models.Transaction, models.Product)
        .join(models.Product, models.Transaction.product_id == models.Product.product_id)
        .where(models.Transaction.transaction_id == transaction_id)
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Giao dịch không tồn tại")
    return row[0], row[1]


@app.post("/api/transactions/{transaction_id}/accept", response_model=schemas.TransactionEnvelope)
def accept_transaction(
    transaction_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    transaction, product = _get_transaction_context(db, transaction_id)
    if product.seller_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Chỉ người bán mới có thể chấp nhận yêu cầu")
    changed = db.execute(
        update(models.Transaction)
        .where(
            models.Transaction.transaction_id == transaction_id,
            models.Transaction.status == "Pending",
        )
        .values(status="Accepted", updated_at=models.utcnow()),
        execution_options={"synchronize_session": False},
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Yêu cầu không còn ở trạng thái chờ người bán")
    _record_transaction_event(
        db,
        transaction_id=transaction_id,
        actor_user_id=current_user.user_id,
        event_type="SELLER_ACCEPTED",
        from_status="Pending",
        to_status="Accepted",
    )
    db.commit()
    db.refresh(transaction)
    return {"status": "success", "message": "Đã chấp nhận yêu cầu mua", "data": transaction}


@app.post("/api/transactions/{transaction_id}/reject", response_model=schemas.TransactionEnvelope)
def reject_transaction(
    transaction_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    transaction, product = _get_transaction_context(db, transaction_id)
    if product.seller_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Chỉ người bán mới có thể từ chối yêu cầu")
    changed = db.execute(
        update(models.Transaction)
        .where(
            models.Transaction.transaction_id == transaction_id,
            models.Transaction.status == "Pending",
        )
        .values(status="Cancelled", updated_at=models.utcnow()),
        execution_options={"synchronize_session": False},
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Chỉ có thể từ chối yêu cầu đang chờ")
    released = db.execute(
        update(models.Product)
        .where(
            models.Product.product_id == transaction.product_id,
            models.Product.status == "Reserved",
        )
        .values(status="Available", updated_at=models.utcnow()),
        execution_options={"synchronize_session": False},
    )
    if released.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Không thể giải phóng sản phẩm; trạng thái dữ liệu đã thay đổi")
    _record_transaction_event(
        db,
        transaction_id=transaction_id,
        actor_user_id=current_user.user_id,
        event_type="SELLER_REJECTED",
        from_status="Pending",
        to_status="Cancelled",
    )
    db.commit()
    db.refresh(transaction)
    return {"status": "success", "message": "Đã từ chối yêu cầu và mở bán lại sản phẩm", "data": transaction}


@app.post("/api/transactions/{transaction_id}/cancel", response_model=schemas.TransactionEnvelope)
def cancel_transaction(
    transaction_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    transaction, product = _get_transaction_context(db, transaction_id)
    is_buyer = transaction.buyer_id == current_user.user_id
    is_seller = product.seller_id == current_user.user_id
    if not (is_buyer or is_seller):
        raise HTTPException(status_code=403, detail="Bạn không tham gia giao dịch này")
    previous_status = transaction.status
    if previous_status not in {"Pending", "Accepted"}:
        raise HTTPException(status_code=409, detail="Giao dịch đã hoàn tất, đã hủy hoặc không thể hủy")
    changed = db.execute(
        update(models.Transaction)
        .where(
            models.Transaction.transaction_id == transaction_id,
            models.Transaction.status == previous_status,
        )
        .values(
            status="Cancelled",
            buyer_confirmed_at=None,
            seller_confirmed_at=None,
            updated_at=models.utcnow(),
        ),
        execution_options={"synchronize_session": False},
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Giao dịch đã hoàn tất, đã hủy hoặc không thể hủy")
    released = db.execute(
        update(models.Product)
        .where(
            models.Product.product_id == transaction.product_id,
            models.Product.status == "Reserved",
        )
        .values(status="Available", updated_at=models.utcnow()),
        execution_options={"synchronize_session": False},
    )
    if released.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Không thể giải phóng sản phẩm; trạng thái dữ liệu đã thay đổi")
    _record_transaction_event(
        db,
        transaction_id=transaction_id,
        actor_user_id=current_user.user_id,
        event_type="BUYER_CANCELLED" if is_buyer else "SELLER_CANCELLED",
        from_status=previous_status,
        to_status="Cancelled",
    )
    db.commit()
    db.refresh(transaction)
    return {"status": "success", "message": "Đã hủy giao dịch và mở bán lại sản phẩm", "data": transaction}


@app.post("/api/transactions/{transaction_id}/confirm-completion", response_model=schemas.TransactionEnvelope)
def confirm_transaction_completion(
    transaction_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    transaction, product = _get_transaction_context(db, transaction_id)
    is_buyer = transaction.buyer_id == current_user.user_id
    is_seller = product.seller_id == current_user.user_id
    if not (is_buyer or is_seller):
        raise HTTPException(status_code=403, detail="Bạn không tham gia giao dịch này")
    if transaction.status != "Accepted":
        raise HTTPException(status_code=409, detail="Chỉ giao dịch đã được người bán chấp nhận mới có thể xác nhận")

    now = models.utcnow()
    if is_buyer:
        changed = db.execute(
            update(models.Transaction)
            .where(
                models.Transaction.transaction_id == transaction_id,
                models.Transaction.status == "Accepted",
                models.Transaction.buyer_confirmed_at.is_(None),
            )
            .values(
                buyer_confirmed_at=now,
                status=case(
                    (models.Transaction.seller_confirmed_at.is_not(None), "Completed"),
                    else_="Accepted",
                ),
                updated_at=now,
            ),
            execution_options={"synchronize_session": False},
        )
    else:
        changed = db.execute(
            update(models.Transaction)
            .where(
                models.Transaction.transaction_id == transaction_id,
                models.Transaction.status == "Accepted",
                models.Transaction.seller_confirmed_at.is_(None),
            )
            .values(
                seller_confirmed_at=now,
                status=case(
                    (models.Transaction.buyer_confirmed_at.is_not(None), "Completed"),
                    else_="Accepted",
                ),
                updated_at=now,
            ),
            execution_options={"synchronize_session": False},
        )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn đã xác nhận rồi hoặc giao dịch vừa thay đổi")

    current_status = db.scalar(
        select(models.Transaction.status).where(models.Transaction.transaction_id == transaction_id)
    )
    if current_status == "Completed":
        sold = db.execute(
            update(models.Product)
            .where(
                models.Product.product_id == transaction.product_id,
                models.Product.status == "Reserved",
            )
            .values(status="Sold", updated_at=models.utcnow()),
            execution_options={"synchronize_session": False},
        )
        if sold.rowcount != 1:
            db.rollback()
            raise HTTPException(status_code=409, detail="Không thể hoàn tất vì sản phẩm không còn ở trạng thái giữ chỗ")

    _record_transaction_event(
        db,
        transaction_id=transaction_id,
        actor_user_id=current_user.user_id,
        event_type="BUYER_CONFIRMED" if is_buyer else "SELLER_CONFIRMED",
        from_status="Accepted",
        to_status=current_status,
        occurred_at=now,
    )
    if current_status == "Completed":
        _record_transaction_event(
            db,
            transaction_id=transaction_id,
            actor_user_id=None,
            event_type="TRANSACTION_COMPLETED",
            from_status="Completed",
            to_status="Completed",
            occurred_at=now,
        )

    db.commit()
    db.refresh(transaction)
    message = (
        "Hai bên đã xác nhận. Giao dịch hoàn tất và sản phẩm được đánh dấu đã bán."
        if transaction.status == "Completed"
        else "Đã ghi nhận xác nhận của bạn. Giao dịch chờ bên còn lại xác nhận."
    )
    return {"status": "success", "message": message, "data": transaction}


@app.post(
    "/api/transactions/{transaction_id}/reviews",
    response_model=schemas.ReviewEnvelope,
    status_code=201,
)
def create_transaction_review(
    transaction_id: int,
    body: schemas.ReviewCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    transaction, product = _get_transaction_context(db, transaction_id)
    if transaction.status != "Completed":
        is_buyer = transaction.buyer_id == current_user.user_id
        is_seller = product.seller_id == current_user.user_id
        if not (is_buyer or is_seller):
            raise HTTPException(status_code=403, detail="Bạn không tham gia giao dịch này")
        raise HTTPException(status_code=409, detail="Chỉ giao dịch Completed mới được đánh giá")

    is_buyer = transaction.buyer_id == current_user.user_id

    historical_seller_id = db.scalar(
        select(_historical_seller_expression())
        .select_from(models.Transaction)
        .join(models.Product, models.Transaction.product_id == models.Product.product_id)
        .where(models.Transaction.transaction_id == transaction_id)
    )
    if historical_seller_id is None:
        if not is_buyer:
            raise HTTPException(status_code=403, detail="Bạn không tham gia giao dịch này")
        raise HTTPException(
            status_code=409,
            detail="Không thể xác minh người bán lịch sử của giao dịch",
        )

    is_seller = historical_seller_id == current_user.user_id
    if not (is_buyer or is_seller):
        raise HTTPException(status_code=403, detail="Bạn không tham gia giao dịch này")

    reviewee_id = historical_seller_id if is_buyer else transaction.buyer_id
    if reviewee_id == current_user.user_id:
        raise HTTPException(status_code=400, detail="Bạn không thể tự đánh giá chính mình")

    existing = db.scalar(
        select(models.Review.review_id).where(
            models.Review.transaction_id == transaction_id,
            models.Review.reviewer_id == current_user.user_id,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail="Bạn đã đánh giá giao dịch này. Hãy chỉnh sửa đánh giá hiện có.",
        )

    review = models.Review(
        transaction_id=transaction_id,
        reviewer_id=current_user.user_id,
        reviewee_id=reviewee_id,
        rating=body.rating,
        comment=body.comment,
    )
    db.add(review)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Bạn đã đánh giá giao dịch này")
    db.refresh(review)
    return {
        "status": "success",
        "message": "Đã gửi đánh giá.",
        "data": review,
    }


def _review_report_data(
    report: models.ReviewReport,
    *,
    assigned_moderator_name: Optional[str] = None,
) -> dict:
    return {
        "report_id": report.report_id,
        "review_id": report.review_id,
        "reason_code": report.reason_code,
        "description": report.description,
        "status": report.status,
        "submitted_at": report.submitted_at,
        "updated_at": report.updated_at,
        "assigned_moderator_user_id": report.assigned_moderator_user_id,
        "assigned_moderator_name": assigned_moderator_name,
        "review_started_at": report.review_started_at,
        "resolved_at": report.resolved_at,
        "resolution_code": report.resolution_code,
    }


def _review_escalation_history(db: Session, report_id: int) -> list[dict]:
    escalations = db.scalars(
        select(models.ReviewReportEscalation)
        .where(models.ReviewReportEscalation.report_id == report_id)
        .order_by(
            models.ReviewReportEscalation.created_at.asc(),
            models.ReviewReportEscalation.escalation_id.asc(),
        )
    ).all()
    return [
        {
            "escalation_id": escalation.escalation_id,
            "report_id": escalation.report_id,
            "actor_user_id": escalation.actor_user_id,
            "reason": escalation.reason,
            "created_at": escalation.created_at,
            "is_legacy": escalation.is_legacy,
        }
        for escalation in escalations
    ]


def _review_release_history(db: Session, report_id: int) -> list[dict]:
    releases = db.scalars(
        select(models.ReviewReportRelease)
        .where(models.ReviewReportRelease.report_id == report_id)
        .order_by(
            models.ReviewReportRelease.created_at.asc(),
            models.ReviewReportRelease.release_id.asc(),
        )
    ).all()
    return [
        {
            "release_id": release.release_id,
            "report_id": release.report_id,
            "actor_user_id": release.actor_user_id,
            "reason": release.reason,
            "created_at": release.created_at,
        }
        for release in releases
    ]


def _escalate_review_report(
    db: Session,
    report: models.ReviewReport,
    *,
    actor_user_id: int,
    reason: str,
    occurred_at,
) -> None:
    db.add(
        models.ReviewReportEscalation(
            report_id=report.report_id,
            actor_user_id=actor_user_id,
            reason=reason,
            created_at=occurred_at,
            is_legacy=False,
        )
    )
    report.status = "Escalated"
    report.assigned_moderator_user_id = None
    report.resolved_at = None
    report.updated_at = occurred_at
    try:
        db.flush()
    except SQLAlchemyError:
        db.rollback()
        raise


def _review_moderation_action_data(action: models.ReviewModerationAction) -> dict:
    return {
        "moderation_action_id": action.moderation_action_id,
        "report_id": action.report_id,
        "administrator_id": action.administrator_id,
        "action_type": action.action_type,
        "reason": action.reason,
        "created_at": action.created_at,
    }


def _lock_review_report(db: Session, report_id: int) -> models.ReviewReport:
    report = db.scalar(
        select(models.ReviewReport)
        .where(models.ReviewReport.report_id == report_id)
        .with_hint(
            models.ReviewReport,
            "WITH (UPDLOCK, HOLDLOCK)",
            dialect_name="mssql",
        )
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Báo cáo đánh giá không tồn tại")
    return report


@app.post(
    "/api/reviews/{review_id}/reports",
    response_model=schemas.ReviewReportEnvelope,
    status_code=201,
)
def submit_review_report(
    review_id: int,
    body: schemas.ReviewReportCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    enforce_rate_limit(db, request, "REVIEW_REPORT", str(current_user.user_id))
    review = db.scalar(
        select(models.Review)
        .where(models.Review.review_id == review_id)
        .with_hint(models.Review, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if review is None:
        raise HTTPException(status_code=404, detail="Đánh giá không tồn tại")
    if review.reviewer_id == current_user.user_id:
        raise HTTPException(status_code=400, detail="Bạn không thể báo cáo đánh giá của chính mình")

    moderation = db.get(models.ReviewModeration, review_id)
    if moderation is not None and moderation.status == "Hidden":
        raise HTTPException(status_code=409, detail="Đánh giá đã bị ẩn")

    active_report = db.scalar(
        select(models.ReviewReport.report_id)
        .where(
            models.ReviewReport.review_id == review_id,
            models.ReviewReport.reporter_user_id == current_user.user_id,
            models.ReviewReport.status.in_(("Submitted", "InReview", "Escalated")),
        )
    )
    if active_report is not None:
        raise HTTPException(status_code=409, detail="Bạn đã gửi báo cáo đang xử lý cho đánh giá này")

    now = models.utcnow()
    report = models.ReviewReport(
        review_id=review_id,
        reporter_user_id=current_user.user_id,
        reason_code=body.reason_code,
        description=body.description,
        status="Submitted",
        submitted_at=now,
        updated_at=now,
    )
    db.add(report)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        duplicate = db.scalar(
            select(models.ReviewReport.report_id)
            .where(
                models.ReviewReport.review_id == review_id,
                models.ReviewReport.reporter_user_id == current_user.user_id,
                models.ReviewReport.status.in_(("Submitted", "InReview", "Escalated")),
            )
        )
        if duplicate is not None:
            raise HTTPException(status_code=409, detail="Bạn đã gửi báo cáo đang xử lý cho đánh giá này")
        raise
    db.refresh(report)
    return {
        "status": "success",
        "message": "Đã tiếp nhận báo cáo đánh giá.",
        "data": _review_report_data(report),
    }


@app.get(
    "/api/reviews/reports/mine",
    response_model=schemas.ReviewReportListEnvelope,
)
def list_my_review_reports(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    reports = db.scalars(
        select(models.ReviewReport)
        .where(models.ReviewReport.reporter_user_id == current_user.user_id)
        .order_by(
            models.ReviewReport.submitted_at.desc(),
            models.ReviewReport.report_id.desc(),
        )
    ).all()
    return {
        "status": "success",
        "data": [_review_report_data(report) for report in reports],
    }


@app.get(
    "/api/moderation/review-reports",
    response_model=schemas.ReviewModerationQueueEnvelope,
)
def list_review_moderation_reports(
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    valid_statuses = {
        "Submitted",
        "InReview",
        "Escalated",
        "Dismissed",
        "Actioned",
    }
    conditions = []
    if status is not None:
        if status not in valid_statuses:
            raise HTTPException(status_code=422, detail="Trạng thái báo cáo không hợp lệ")
        conditions.append(models.ReviewReport.status == status)
    else:
        conditions.append(
            models.ReviewReport.status.in_(("Submitted", "InReview", "Escalated"))
        )
    total = (
        db.scalar(
            select(func.count()).select_from(models.ReviewReport).where(*conditions)
        )
        or 0
    )
    reports = db.scalars(
        select(models.ReviewReport)
        .where(*conditions)
        .order_by(
            models.ReviewReport.submitted_at.asc(),
            models.ReviewReport.report_id.asc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    data = []
    for report in reports:
        assigned_name = None
        if report.assigned_moderator_user_id is not None:
            assigned = db.get(models.User, report.assigned_moderator_user_id)
            assigned_name = assigned.full_name if assigned is not None else None
        data.append(_review_report_data(report, assigned_moderator_name=assigned_name))
    return {
        "status": "success",
        "data": data,
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": math.ceil(total / page_size) if total else 0,
        },
    }


def _review_detail_context(db: Session, review: models.Review) -> tuple[dict, dict, models.User, models.User]:
    transaction = db.get(models.Transaction, review.transaction_id)
    reviewer = db.get(models.User, review.reviewer_id)
    reviewee = db.get(models.User, review.reviewee_id)
    if transaction is None or reviewer is None or reviewee is None:
        raise HTTPException(status_code=409, detail="Dữ liệu đánh giá không đầy đủ")
    review_data = {
        "review_id": review.review_id,
        "transaction_id": review.transaction_id,
        "reviewer_id": review.reviewer_id,
        "reviewee_id": review.reviewee_id,
        "rating": review.rating,
        "comment": review.comment,
        "created_at": review.created_at,
        "updated_at": review.updated_at,
    }
    transaction_data = {
        "transaction_id": transaction.transaction_id,
        "product_id": transaction.product_id,
        "buyer_id": transaction.buyer_id,
        "status": transaction.status,
        "amount": float(transaction.amount),
    }
    return review_data, transaction_data, reviewer, reviewee


@app.get(
    "/api/moderation/review-reports/{report_id}",
    response_model=schemas.ReviewModerationReportEnvelope,
)
def get_review_moderation_report(
    report_id: int,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    report = db.get(models.ReviewReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Báo cáo đánh giá không tồn tại")
    review = db.get(models.Review, report.review_id)
    if review is None:
        raise HTTPException(status_code=409, detail="Dữ liệu đánh giá không đầy đủ")
    review_data, transaction_data, _, _ = _review_detail_context(db, review)
    moderation = db.get(models.ReviewModeration, review.review_id)
    actions = db.scalars(
        select(models.ReviewModerationAction)
        .where(models.ReviewModerationAction.review_id == review.review_id)
        .order_by(
            models.ReviewModerationAction.created_at.asc(),
            models.ReviewModerationAction.moderation_action_id.asc(),
        )
    ).all()
    assigned_name = None
    if report.assigned_moderator_user_id is not None:
        assigned = db.get(models.User, report.assigned_moderator_user_id)
        assigned_name = assigned.full_name if assigned is not None else None
    return {
        "status": "success",
        "message": "Đã lấy chi tiết báo cáo đánh giá.",
        "data": {
            **_review_report_data(report, assigned_moderator_name=assigned_name),
            "review": review_data,
            "transaction": transaction_data,
            "moderation": {
                "status": moderation.status if moderation is not None else "Visible",
            },
            "actions": [
                _review_moderation_action_data(action) for action in actions
            ],
            "releases": _review_release_history(db, report_id),
        },
    }


@app.post(
    "/api/moderation/review-reports/{report_id}/claim",
    response_model=schemas.ReviewModerationReportEnvelope,
)
def claim_review_moderation_report(
    report_id: int,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    current_user, role_code = moderator
    report = _lock_review_report(db, report_id)
    if report.status == "InReview":
        if report.assigned_moderator_user_id != current_user.user_id:
            raise HTTPException(status_code=409, detail="Báo cáo đang được người điều hành khác nhận")
    elif report.status == "Submitted":
        report.status = "InReview"
        report.assigned_moderator_user_id = current_user.user_id
        if report.review_started_at is None:
            report.review_started_at = models.utcnow()
        report.updated_at = models.utcnow()
    elif report.status == "Escalated":
        if role_code != "ADMIN":
            raise HTTPException(status_code=403, detail="Chỉ ADMIN có thể nhận báo cáo đã chuyển cấp")
        if report.assigned_moderator_user_id is not None:
            raise HTTPException(status_code=409, detail="Báo cáo đã được người điều hành khác nhận")
        report.status = "InReview"
        report.assigned_moderator_user_id = current_user.user_id
        if report.review_started_at is None:
            report.review_started_at = models.utcnow()
        report.updated_at = models.utcnow()
    else:
        raise HTTPException(status_code=409, detail="Báo cáo không còn ở trạng thái có thể nhận")
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(report)
    return get_review_moderation_report(
        report_id,
        db=db,
        moderator=moderator,
    )


@app.post(
    "/api/moderation/review-reports/{report_id}/release",
    response_model=schemas.ReviewModerationReportEnvelope,
)
def release_review_moderation_report(
    report_id: int,
    body: schemas.ReviewReportReleaseRequest,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    current_user, _ = moderator
    report = _lock_review_report(db, report_id)
    if report.status != "InReview":
        raise HTTPException(status_code=409, detail="Chỉ có thể trả báo cáo đang được xem xét")
    if report.assigned_moderator_user_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Chỉ người đang nhận báo cáo mới có thể trả báo cáo")
    report.status = "Submitted"
    report.assigned_moderator_user_id = None
    report.resolution_code = None
    report.resolution_note = None
    report.resolved_at = None
    occurred_at = models.utcnow()
    report.updated_at = occurred_at
    db.add(
        models.ReviewReportRelease(
            report_id=report.report_id,
            actor_user_id=current_user.user_id,
            reason=body.reason,
            created_at=occurred_at,
        )
    )
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(report)
    return get_review_moderation_report(
        report_id,
        db=db,
        moderator=moderator,
    )


@app.post(
    "/api/moderation/review-reports/{report_id}/decision",
    response_model=schemas.ReviewModerationReportEnvelope,
)
def decide_review_moderation_report(
    report_id: int,
    body: schemas.ReviewModerationDecisionRequest,
    db: Session = Depends(get_db),
    moderator: tuple[models.User, str] = Depends(require_moderator),
):
    current_user, _ = moderator
    report = _lock_review_report(db, report_id)
    if (
        report.status != "InReview"
        or report.assigned_moderator_user_id != current_user.user_id
    ):
        raise HTTPException(status_code=409, detail="Chỉ người đang nhận báo cáo mới có thể ra quyết định")
    now = models.utcnow()
    if body.decision == "Dismiss":
        report.status = "Dismissed"
        report.resolution_code = "Dismissed"
        report.resolution_note = body.reason
        report.resolved_at = now
    else:
        _escalate_review_report(
            db,
            report,
            actor_user_id=current_user.user_id,
            reason=body.reason,
            occurred_at=now,
        )
    report.updated_at = now
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(report)
    return get_review_moderation_report(
        report_id,
        db=db,
        moderator=moderator,
    )


@app.post(
    "/api/moderation/reviews/{review_id}/hide",
    response_model=schemas.ReviewModerationMessageEnvelope,
)
def hide_review(
    review_id: int,
    body: schemas.ReviewModerationRequest,
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(require_admin),
):
    review = db.scalar(
        select(models.Review)
        .where(models.Review.review_id == review_id)
        .with_hint(models.Review, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if review is None:
        raise HTTPException(status_code=404, detail="Đánh giá không tồn tại")
    moderation = db.scalar(
        select(models.ReviewModeration)
        .where(models.ReviewModeration.review_id == review_id)
        .with_hint(
            models.ReviewModeration,
            "WITH (UPDLOCK, HOLDLOCK)",
            dialect_name="mssql",
        )
    )
    if moderation is not None and moderation.status == "Hidden":
        raise HTTPException(status_code=409, detail="Đánh giá đã ở trạng thái ẩn")

    now = models.utcnow()
    supplied_report = None
    if body.report_id is not None:
        supplied_report = _lock_review_report(db, body.report_id)
        if supplied_report.review_id != review_id:
            raise HTTPException(status_code=409, detail="Báo cáo không thuộc đánh giá này")
        if supplied_report.status not in ("Submitted", "InReview", "Escalated"):
            raise HTTPException(status_code=409, detail="Báo cáo không còn ở trạng thái xử lý")

    if moderation is None:
        moderation = models.ReviewModeration(
            review_id=review_id,
            status="Hidden",
            updated_by_user_id=current_admin.user_id,
            reason=body.reason,
            created_at=now,
            updated_at=now,
        )
        db.add(moderation)
    else:
        moderation.status = "Hidden"
        moderation.updated_by_user_id = current_admin.user_id
        moderation.reason = body.reason
        moderation.updated_at = now

    action = models.ReviewModerationAction(
        review_id=review_id,
        report_id=body.report_id,
        administrator_id=current_admin.user_id,
        action_type="Hide",
        reason=body.reason,
        created_at=now,
    )
    db.add(action)

    if supplied_report is not None:
        supplied_report.status = "Actioned"
        supplied_report.resolution_code = "Actioned"
        supplied_report.resolution_note = body.internal_note or body.reason
        supplied_report.resolved_at = now
        supplied_report.updated_at = now

    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return {
        "status": "success",
        "message": "Đã ẩn đánh giá.",
    }


@app.post(
    "/api/moderation/reviews/{review_id}/restore",
    response_model=schemas.ReviewModerationMessageEnvelope,
)
def restore_review(
    review_id: int,
    body: schemas.ReviewRestoreRequest,
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(require_admin),
):
    review = db.scalar(
        select(models.Review)
        .where(models.Review.review_id == review_id)
        .with_hint(models.Review, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")
    )
    if review is None:
        raise HTTPException(status_code=404, detail="Đánh giá không tồn tại")
    moderation = db.scalar(
        select(models.ReviewModeration)
        .where(models.ReviewModeration.review_id == review_id)
        .with_hint(
            models.ReviewModeration,
            "WITH (UPDLOCK, HOLDLOCK)",
            dialect_name="mssql",
        )
    )
    if moderation is None or moderation.status != "Hidden":
        raise HTTPException(status_code=409, detail="Đánh giá không ở trạng thái ẩn")

    unresolved = db.scalar(
        select(models.ReviewReport.report_id)
        .where(
            models.ReviewReport.review_id == review_id,
            models.ReviewReport.status.in_(("Submitted", "InReview", "Escalated")),
        )
        .limit(1)
    )
    if unresolved is not None:
        raise HTTPException(status_code=409, detail="Đánh giá vẫn còn báo cáo chưa được giải quyết")

    now = models.utcnow()
    moderation.status = "Visible"
    moderation.updated_by_user_id = current_admin.user_id
    moderation.reason = body.reason
    moderation.updated_at = now
    db.add(
        models.ReviewModerationAction(
            review_id=review_id,
            report_id=None,
            administrator_id=current_admin.user_id,
            action_type="Restore",
            reason=body.reason,
            created_at=now,
        )
    )
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return {
        "status": "success",
        "message": "Đã khôi phục đánh giá.",
    }


@app.get(
    "/api/moderation/reviews/{review_id}",
    response_model=schemas.ReviewModerationDetailEnvelope,
)
def get_review_moderation_detail(
    review_id: int,
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(require_admin),
):
    review = db.get(models.Review, review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Đánh giá không tồn tại")
    review_data, transaction_data, reviewer, reviewee = _review_detail_context(db, review)
    moderation = db.get(models.ReviewModeration, review_id)
    reports = db.scalars(
        select(models.ReviewReport)
        .where(models.ReviewReport.review_id == review_id)
        .order_by(
            models.ReviewReport.submitted_at.asc(),
            models.ReviewReport.report_id.asc(),
        )
    ).all()
    actions = db.scalars(
        select(models.ReviewModerationAction)
        .where(models.ReviewModerationAction.review_id == review_id)
        .order_by(
            models.ReviewModerationAction.created_at.asc(),
            models.ReviewModerationAction.moderation_action_id.asc(),
        )
    ).all()
    escalations = []
    releases = []
    for report in reports:
        escalations.extend(_review_escalation_history(db, report.report_id))
        releases.extend(_review_release_history(db, report.report_id))
    return {
        "status": "success",
        "data": {
            "review": review_data,
            "reviewer": {
                "user_id": reviewer.user_id,
                "full_name": reviewer.full_name,
            },
            "reviewee": {
                "user_id": reviewee.user_id,
                "full_name": reviewee.full_name,
            },
            "transaction": transaction_data,
            "moderation": {
                "status": moderation.status if moderation is not None else "Visible",
            },
            "reports": [_review_report_data(report) for report in reports],
            "actions": [
                _review_moderation_action_data(action) for action in actions
            ],
            "escalations": escalations,
            "releases": releases,
        },
    }


@app.patch("/api/reviews/{review_id}", response_model=schemas.ReviewEnvelope)
def update_review(
    review_id: int,
    body: schemas.ReviewUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    review = db.get(models.Review, review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Đánh giá không tồn tại")
    if review.reviewer_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="Bạn chỉ có thể chỉnh sửa đánh giá của chính mình")

    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(review, field, value)
    review.updated_at = models.utcnow()
    db.commit()
    db.refresh(review)
    return {
        "status": "success",
        "message": "Đã cập nhật đánh giá.",
        "data": review,
    }


_SELLER_ACTOR_EVENT_TYPES = (
    "SELLER_ACCEPTED",
    "SELLER_REJECTED",
    "SELLER_CANCELLED",
    "SELLER_CONFIRMED",
)


def _historical_seller_expression():
    seller_event_actor_id = (
        select(models.TransactionEvent.actor_user_id)
        .where(
            models.TransactionEvent.transaction_id == models.Transaction.transaction_id,
            models.TransactionEvent.event_type.in_(_SELLER_ACTOR_EVENT_TYPES),
            models.TransactionEvent.actor_user_id.is_not(None),
        )
        .order_by(
            models.TransactionEvent.occurred_at.asc(),
            models.TransactionEvent.event_id.asc(),
        )
        .limit(1)
        .correlate(models.Transaction)
        .scalar_subquery()
    )
    seller_event_actor_count = (
        select(func.count(func.distinct(models.TransactionEvent.actor_user_id)))
        .where(
            models.TransactionEvent.transaction_id == models.Transaction.transaction_id,
            models.TransactionEvent.event_type.in_(_SELLER_ACTOR_EVENT_TYPES),
            models.TransactionEvent.actor_user_id.is_not(None),
        )
        .correlate(models.Transaction)
        .scalar_subquery()
    )
    seller_event_count = (
        select(func.count(models.TransactionEvent.event_id))
        .where(
            models.TransactionEvent.transaction_id == models.Transaction.transaction_id,
            models.TransactionEvent.event_type.in_(_SELLER_ACTOR_EVENT_TYPES),
        )
        .correlate(models.Transaction)
        .scalar_subquery()
    )
    seller_event_null_actor_count = (
        select(func.count(models.TransactionEvent.event_id))
        .where(
            models.TransactionEvent.transaction_id == models.Transaction.transaction_id,
            models.TransactionEvent.event_type.in_(_SELLER_ACTOR_EVENT_TYPES),
            models.TransactionEvent.actor_user_id.is_(None),
        )
        .correlate(models.Transaction)
        .scalar_subquery()
    )
    accepted_event_exists = (
        select(models.TransactionEvent.event_id)
        .where(
            models.TransactionEvent.transaction_id == models.Transaction.transaction_id,
            models.TransactionEvent.event_type == "SELLER_ACCEPTED",
            models.TransactionEvent.actor_user_id.is_not(None),
        )
        .correlate(models.Transaction)
        .exists()
    )
    consistent_event_seller = case(
        (
            (seller_event_count > 0)
            & (seller_event_null_actor_count == 0)
            & (seller_event_actor_count == 1),
            seller_event_actor_id,
        ),
        else_=None,
    )
    return case(
        (
            models.Transaction.status == "Completed",
            case(
                (
                    accepted_event_exists
                    & (seller_event_null_actor_count == 0)
                    & (seller_event_actor_count == 1),
                    seller_event_actor_id,
                ),
                else_=None,
            ),
        ),
        (seller_event_count > 0, consistent_event_seller),
        (
            (models.Transaction.status == "Pending")
            & (models.Product.status == "Reserved"),
            models.Product.seller_id,
        ),
        else_=None,
    )


def _transaction_history(
    db: Session,
    user_id: int,
    *,
    buyer: bool,
) -> list[dict]:
    buyer_user = aliased(models.User)
    seller_user = aliased(models.User)
    historical_seller_id = _historical_seller_expression()
    rows = db.execute(
        select(models.Transaction, models.Product, buyer_user, seller_user)
        .join(models.Product, models.Transaction.product_id == models.Product.product_id)
        .join(buyer_user, models.Transaction.buyer_id == buyer_user.user_id)
        .outerjoin(seller_user, historical_seller_id == seller_user.user_id)
        .where(
            models.Transaction.buyer_id == user_id
            if buyer
            else historical_seller_id == user_id
        )
        .order_by(models.Transaction.transaction_date.desc(), models.Transaction.transaction_id.desc())
    ).all()
    transaction_ids = [transaction.transaction_id for transaction, *_ in rows]
    events_by_transaction: dict[int, list[dict]] = {transaction_id: [] for transaction_id in transaction_ids}
    if transaction_ids:
        event_actor = aliased(models.User)
        event_rows = db.execute(
            select(models.TransactionEvent, event_actor)
            .outerjoin(
                event_actor,
                models.TransactionEvent.actor_user_id == event_actor.user_id,
            )
            .where(models.TransactionEvent.transaction_id.in_(transaction_ids))
            .order_by(
                models.TransactionEvent.occurred_at.asc(),
                models.TransactionEvent.event_id.asc(),
            )
        ).all()
        for event, actor in event_rows:
            events_by_transaction[event.transaction_id].append(
                {
                    "event_id": event.event_id,
                    "event_type": event.event_type,
                    "from_status": event.from_status,
                    "to_status": event.to_status,
                    "occurred_at": event.occurred_at,
                    "actor": (
                        {"user_id": actor.user_id, "full_name": actor.full_name}
                        if actor is not None
                        else None
                    ),
                }
            )

    reviews = (
        db.scalars(
            select(models.Review).where(
                models.Review.reviewer_id == user_id,
                models.Review.transaction_id.in_(transaction_ids),
                _public_review_visibility_condition(),
            )
        ).all()
        if transaction_ids
        else []
    )
    reviews_by_transaction = {review.transaction_id: review for review in reviews}

    history = []
    for transaction, product, buyer_user, seller_user in rows:
        own_review = reviews_by_transaction.get(transaction.transaction_id)
        history.append(
            {
                "transaction_id": transaction.transaction_id,
                "product_id": transaction.product_id,
                "amount": transaction.amount,
                "status": transaction.status,
                "transaction_date": transaction.transaction_date,
                "buyer_confirmed_at": transaction.buyer_confirmed_at,
                "seller_confirmed_at": transaction.seller_confirmed_at,
                "product_title": product.title,
                "buyer": {"user_id": buyer_user.user_id, "full_name": buyer_user.full_name},
                "seller": (
                    {"user_id": seller_user.user_id, "full_name": seller_user.full_name}
                    if seller_user is not None
                    else None
                ),
                "my_review": (
                    {
                        "review_id": own_review.review_id,
                        "rating": own_review.rating,
                        "comment": own_review.comment,
                        "created_at": own_review.created_at,
                        "updated_at": own_review.updated_at,
                    }
                    if own_review
                    else None
                ),
                "events": events_by_transaction.get(transaction.transaction_id, []),
            }
        )
    return history


@app.get("/api/transactions/purchases", response_model=schemas.TransactionHistoryListEnvelope)
def list_purchases(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    return {"status": "success", "data": _transaction_history(db, current_user.user_id, buyer=True)}


@app.get("/api/transactions/sales", response_model=schemas.TransactionHistoryListEnvelope)
def list_sales(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    return {"status": "success", "data": _transaction_history(db, current_user.user_id, buyer=False)}
