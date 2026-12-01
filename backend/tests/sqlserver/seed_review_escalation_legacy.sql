SET QUOTED_IDENTIFIER ON;
SET NOCOUNT ON;
SET XACT_ABORT ON;

DECLARE @category_id INT;
DECLARE @seller_id INT;
DECLARE @buyer_id INT;
DECLARE @legacy_reporter_id INT;
DECLARE @other_reporter_id INT;
DECLARE @product_id INT;
DECLARE @transaction_id INT;
DECLARE @review_id INT;

SELECT TOP (1) @category_id = category_id
FROM dbo.CATEGORIES
WHERE category_name = N'Khác'
ORDER BY category_id;

IF @category_id IS NULL
BEGIN
    INSERT INTO dbo.CATEGORIES (category_name) VALUES (N'Khác');
    SET @category_id = CONVERT(INT, SCOPE_IDENTITY());
END;

INSERT INTO dbo.USERS (student_id, email, password_hash, full_name, major)
VALUES ('88000001', '88000001@gm.uit.edu.vn', 'phase2a-test-hash', N'Phase 2A Seller', N'Test');
SET @seller_id = CONVERT(INT, SCOPE_IDENTITY());

INSERT INTO dbo.USERS (student_id, email, password_hash, full_name, major)
VALUES ('88000002', '88000002@gm.uit.edu.vn', 'phase2a-test-hash', N'Phase 2A Buyer', N'Test');
SET @buyer_id = CONVERT(INT, SCOPE_IDENTITY());

INSERT INTO dbo.USERS (student_id, email, password_hash, full_name, major)
VALUES ('88000003', '88000003@gm.uit.edu.vn', 'phase2a-test-hash', N'Legacy Reporter', N'Test');
SET @legacy_reporter_id = CONVERT(INT, SCOPE_IDENTITY());

INSERT INTO dbo.USERS (student_id, email, password_hash, full_name, major)
VALUES ('88000004', '88000004@gm.uit.edu.vn', 'phase2a-test-hash', N'Other Reporter', N'Test');
SET @other_reporter_id = CONVERT(INT, SCOPE_IDENTITY());

INSERT INTO dbo.PRODUCTS (seller_id, category_id, title, price, condition, status)
VALUES (@seller_id, @category_id, N'Phase 2A migration fixture', 100, 'Good', 'Sold');
SET @product_id = CONVERT(INT, SCOPE_IDENTITY());

INSERT INTO dbo.TRANSACTIONS (product_id, buyer_id, amount, status)
VALUES (@product_id, @buyer_id, 90, 'Completed');
SET @transaction_id = CONVERT(INT, SCOPE_IDENTITY());

INSERT INTO dbo.REVIEWS (transaction_id, reviewer_id, reviewee_id, rating, comment)
VALUES (@transaction_id, @buyer_id, @seller_id, 5, N'Phase 2A migration fixture');
SET @review_id = CONVERT(INT, SCOPE_IDENTITY());

INSERT INTO dbo.REVIEW_REPORTS (
    review_id, reporter_user_id, reason_code, description, status,
    resolution_code, resolution_note, resolved_at
)
VALUES (
    @review_id, @legacy_reporter_id, 'OTHER', N'phase2a:legacy-escalated', 'Escalated',
    'Escalated', N'Preserve this legacy escalation reason', NULL
);

INSERT INTO dbo.REVIEW_REPORTS (
    review_id, reporter_user_id, reason_code, description, status,
    resolution_code, resolution_note, resolved_at
)
VALUES (
    @review_id, @other_reporter_id, 'OTHER', N'phase2a:legacy-dismissed', 'Dismissed',
    'Dismissed', N'Keep this existing final decision', SYSUTCDATETIME()
);
