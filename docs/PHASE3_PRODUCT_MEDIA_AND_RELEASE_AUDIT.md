# Phase 3 — Moderation Release Audit and Product Media

## Moderation release history

Review-report releases are stored in `review_report_releases` /
`REVIEW_REPORT_RELEASES`. Each row records the report ID, authenticated actor
ID, trimmed reason, and UTC occurred timestamp. State transition and audit
insert occur in the same database transaction. SQLite and SQL Server append-only
triggers reject UPDATE and DELETE. Moderator and admin detail responses include
the history; public report/review/profile responses do not expose it.

## Product media

`product_media` / `PRODUCT_MEDIA` stores metadata and a random storage object
key. It does not store presigned URLs. Active rows have unique per-product sort
order and at most one cover. `lifecycle` is `Active`, `PendingDeletion`, or
`Deleted`.

Supported image formats are JPEG, PNG, and WebP. Uploads are limited to 8 active
images per product, 10 MiB per file, 8000 pixels per dimension, and 40 megapixels.
Pillow verifies and decodes the signature/format and re-encodes the image without
EXIF metadata. Object keys use `products/{product_id}/{secure-random}.{ext}`.

Only verified sellers may change media for an Available, unheld, and transaction-free
product. Reserved, Sold, hidden, and moderated-held listings are conservatively
blocked.

Upload database failure compensates by deleting the newly written object.
Delete marks metadata `PendingDeletion` before storage cleanup. Cleanup can then
be retried by `backend/cleanup_product_media.py`; successful cleanup marks the
metadata `Deleted`. Storage failure leaves the row pending for retry.

Local storage serves only object keys that exist as Active product-media records
through `/api/media/local/{key}`. R2/S3 storage remains private and generates
15-minute presigned GET URLs without persisting them.

## Deployment status

Local filesystem and mocked S3 tests are the only storage levels verified by
automated tests. R2 staging and R2 production credentials are not configured
from this repository, so real R2 and SMTP writes remain NOT VERIFIED.
SQL Server runtime integration requires a disposable `*_Test` database and is
not run against application or production databases.
