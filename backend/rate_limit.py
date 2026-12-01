import hashlib
import hmac
import math
import os
from datetime import datetime, timedelta, timezone
from itertools import count

from fastapi import HTTPException, Request, status
from sqlalchemy import case, delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models

_cleanup_counter = count(1)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _window_seconds() -> int:
    value = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "900"))
    if value < 1:
        raise RuntimeError("RATE_LIMIT_WINDOW_SECONDS must be positive")
    return value


def _identity_hash(scope: str, value: str) -> str:
    secret = os.environ.get("JWT_SECRET")
    if not secret:
        raise RuntimeError("JWT_SECRET is required for rate-limit identifier hashing")
    message = f"{scope}:{value}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _consume_bucket(
    db: Session,
    bucket_key: str,
    now: datetime,
    cutoff: datetime,
) -> tuple[int, datetime]:
    bucket = models.RateLimitBucket
    increment = case(
        (bucket.request_count < 1_000_000, bucket.request_count + 1),
        else_=bucket.request_count,
    )

    for attempt in range(2):
        active = db.execute(
            update(bucket)
            .where(
                bucket.bucket_key == bucket_key,
                bucket.window_start >= cutoff,
            )
            .values(request_count=increment)
        )
        if active.rowcount:
            row = db.get(bucket, bucket_key)
            result = (row.request_count, row.window_start)
            db.commit()
            return result

        expired = db.execute(
            update(bucket)
            .where(
                bucket.bucket_key == bucket_key,
                bucket.window_start < cutoff,
            )
            .values(window_start=now, request_count=1)
        )
        if expired.rowcount:
            db.commit()
            return 1, now

        db.add(
            models.RateLimitBucket(
                bucket_key=bucket_key,
                window_start=now,
                request_count=1,
            )
        )
        try:
            db.commit()
            return 1, now
        except IntegrityError:
            db.rollback()
            if attempt == 1:
                raise

    raise RuntimeError("Unable to update shared rate-limit bucket")


def enforce_rate_limit(
    db: Session,
    request: Request,
    policy: str,
    account_identity: str | None = None,
) -> None:
    window_seconds = _window_seconds()
    now = _now()
    cutoff = now - timedelta(seconds=window_seconds)
    client_ip = request.client.host if request.client else "unknown"

    checks = [
        ("ip", client_ip, int(os.getenv(f"RATE_LIMIT_{policy}_IP", "60"))),
    ]
    if account_identity is not None:
        checks.append(
            (
                "account",
                account_identity,
                int(os.getenv(f"RATE_LIMIT_{policy}_ACCOUNT", "10")),
            )
        )

    for scope, identity, maximum in checks:
        if maximum < 1:
            raise RuntimeError(f"RATE_LIMIT_{policy}_{scope.upper()} must be positive")
        key = _identity_hash(f"{policy}:{scope}", identity)
        request_count, window_start = _consume_bucket(db, key, now, cutoff)
        if request_count > maximum:
            retry_after = max(
                1,
                math.ceil(
                    (window_start + timedelta(seconds=window_seconds) - now).total_seconds()
                ),
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Quá nhiều yêu cầu. Vui lòng thử lại sau.",
                headers={"Retry-After": str(retry_after)},
            )

    if next(_cleanup_counter) % 512 == 0:
        db.execute(
            delete(models.RateLimitBucket).where(
                models.RateLimitBucket.window_start
                < now - timedelta(seconds=window_seconds * 2)
            )
        )
        db.commit()
