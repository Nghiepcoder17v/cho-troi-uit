"""Retry-safe cleanup for product media objects in PendingDeletion state."""
from __future__ import annotations

from sqlalchemy import select

from database import SessionLocal
from media_storage import create_media_storage
import models


def cleanup_pending_product_media(limit: int = 100) -> tuple[int, int]:
    if limit < 1:
        raise ValueError("limit must be positive")

    storage = create_media_storage()
    deleted = 0
    failed = 0
    with SessionLocal() as db:
        pending = db.scalars(
            select(models.ProductMedia)
            .where(models.ProductMedia.lifecycle == "PendingDeletion")
            .order_by(models.ProductMedia.media_id.asc())
            .limit(limit)
        ).all()
        for media in pending:
            try:
                storage.delete(media.object_key)
                media.lifecycle = "Deleted"
                db.commit()
                deleted += 1
            except Exception:
                db.rollback()
                failed += 1
    return deleted, failed


if __name__ == "__main__":
    cleaned, failures = cleanup_pending_product_media()
    print(f"Cleaned={cleaned} Failed={failures}")
