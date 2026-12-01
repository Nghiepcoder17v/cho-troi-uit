SET NOCOUNT ON;
SET XACT_ABORT ON;

CREATE TABLE dbo.dim_product (
    product_key INT IDENTITY(1,1) NOT NULL,
    product_id INT NOT NULL,
    category_id INT NOT NULL,
    category_name NVARCHAR(50) NOT NULL,
    title NVARCHAR(200) NOT NULL,
    condition VARCHAR(20) NOT NULL,
    list_price DECIMAL(10,2) NOT NULL,
    current_status VARCHAR(20) NOT NULL,
    listed_at DATETIME2(0) NOT NULL,
    etl_loaded_at DATETIME2(0) NOT NULL,
    CONSTRAINT PK_dim_product PRIMARY KEY CLUSTERED (product_key),
    CONSTRAINT UQ_dim_product_product_id UNIQUE (product_id)
);

INSERT INTO dbo.dim_product (
    product_id, category_id, category_name, title, condition, list_price,
    current_status, listed_at, etl_loaded_at
)
VALUES (
    90001, 1, N'Khác', N'Legacy SCD2 migration fixture', 'Good', 100,
    'Available', '2026-01-02T03:04:05', '2026-01-03T03:04:05'
);
