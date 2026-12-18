<div align="center">

<a href="https://github.com/Nghiepcoder17v/cho-troi-uit">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Nghiepcoder17v/Nghiepcoder17v/main/assets/card-cho-troi-uit-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Nghiepcoder17v/Nghiepcoder17v/main/assets/card-cho-troi-uit-light.svg">
  <img alt="Chợ Trời UIT — UIT student marketplace and end-to-end data pipeline" src="https://raw.githubusercontent.com/Nghiepcoder17v/Nghiepcoder17v/main/assets/card-cho-troi-uit-light.svg" width="900">
</picture>
</a>

[![CI](https://img.shields.io/github/actions/workflow/status/Nghiepcoder17v/cho-troi-uit/ci.yml?branch=main&style=flat-square&logo=githubactions&logoColor=white&label=CI)](https://github.com/Nghiepcoder17v/cho-troi-uit/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-20232A?style=flat-square&logo=react&logoColor=61DAFB)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white)
![SQL Server](https://img.shields.io/badge/SQL%20Server-CC2927?style=flat-square&logo=microsoftsqlserver&logoColor=white)
![Docker](https://img.shields.io/badge/Docker%20Compose-2496ED?style=flat-square&logo=docker&logoColor=white)

</div>

A student-to-student marketplace built for the **UIT community**, paired with an end-to-end data engineering pipeline. The project connects a transactional application (OLTP) to a Star Schema Data Warehouse and a set of SQL analytics.

🇻🇳 *Chợ Trời UIT giúp sinh viên UIT đăng bán, tìm mua và trao đổi đồ cũ; đồng thời là dự án thực hành Backend, Data Engineering và phân tích dữ liệu.*

## What it does

- **Campus marketplace:** UIT email registration and verification, product listings, product images, saved products, and buyer-to-seller purchase requests.
- **Transaction workflow:** sellers accept or reject requests; both parties confirm completion before a transaction becomes eligible for reviews.
- **Trust and moderation:** two-way reviews, review reports, moderation workflows, and separate `MODERATOR` / `ADMIN` permissions with role-assignment history.
- **Account security:** bcrypt password hashing, JWT sessions in `HttpOnly` / `Secure` / `SameSite=Lax` cookies, email verification, session revocation, and database-backed rate limiting.

## Data engineering

The data pipeline moves operational data into an analytical warehouse:

`SQL Server OLTP → Incremental Python ETL → Star Schema DWH → SQL Analytics`

- **Incremental extraction:** per-table watermarks with a five-minute overlap window to account for late updates.
- **Reliable loading:** idempotent upserts; dimension/fact loading and watermark updates share a DWH transaction.
- **Historical modeling:** `dim_product` uses **SCD Type 2** to preserve product attributes over time. `dim_user` and `dim_date` use Type 1 behavior.
- **Data quality and observability:** rejected rows are retained for inspection, source-to-warehouse counts are reconciled, and every ETL run is recorded.
- **Scheduled execution:** optional scheduler with bounded retries, exponential backoff, and a SQL Server application lock to prevent overlapping runs.

### SQL analytics

Run `python data_pipeline/run_analytics.py --list` to see the available queries.

| Query | Business question |
| --- | --- |
| `top3_majors_it` | Which majors buy the most IT equipment? |
| `books_peak_month` | When do textbook transactions peak? |
| `days_to_sell_by_category` | How long do products take to sell by category? |
| `seller_pareto` | How concentrated are sales among sellers? |
| `listing_sell_through_by_category` | What proportion of listings sell in each category? |

## Architecture

```mermaid
flowchart LR
    FE["React + TypeScript"] --> N["Nginx"]
    N --> API["FastAPI"]
    API --> OLTP[("SQL Server · OLTP")]
    OLTP --> ETL["Python ETL"]
    ETL --> DWH[("SQL Server · Star Schema DWH")]
    DWH --> A["SQL Analytics"]
```

## Tech stack

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-D71F00?style=flat-square&logo=sqlalchemy&logoColor=white)
![SQL Server](https://img.shields.io/badge/SQL%20Server-CC2927?style=flat-square&logo=microsoftsqlserver&logoColor=white)
![Pandas](https://img.shields.io/badge/Pandas-150458?style=flat-square&logo=pandas&logoColor=white)
![React](https://img.shields.io/badge/React-20232A?style=flat-square&logo=react&logoColor=61DAFB)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white)
![Vite](https://img.shields.io/badge/Vite-646CFF?style=flat-square&logo=vite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white)
![GitHub Actions](https://img.shields.io/badge/GitHub%20Actions-2088FF?style=flat-square&logo=githubactions&logoColor=white)

**Focus areas:** REST APIs · authentication · transaction workflows · SQL Server · dimensional modeling · incremental ETL · data quality · SQL analytics

## Getting started

### Run with Docker Compose

**Requirements:** Docker Desktop with Docker Compose v2 or later. Allow at least 4 GB of memory for Docker Desktop.

```powershell
git clone https://github.com/Nghiepcoder17v/cho-troi-uit.git
cd cho-troi-uit

Copy-Item .env.compose.example .env.compose
```

Edit `.env.compose` and set a strong `MSSQL_SA_PASSWORD` and a `JWT_SECRET` (at least 32 characters). Generate a secret with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Build and start the application:

```powershell
docker compose --env-file .env.compose up --build
```

Open **http://localhost:8080**.

Run the data tools when needed:

```powershell
# Initial or incremental ETL run
docker compose --env-file .env.compose --profile tools run --rm etl

# Run SQL analytics
docker compose --env-file .env.compose --profile tools run --rm analytics

# Enable scheduled ETL
docker compose --env-file .env.compose --profile automation up -d etl-scheduler
```

See [Docker Compose setup](docs/DOCKER_COMPOSE.md) and [ETL automation](docs/ETL_AUTOMATION.md) for configuration and operational details.

> **Local development only:** the sample Compose configuration uses SQL Server's `sa` account. A production deployment should use a dedicated least-privilege application principal. Review the [DB6 rollout checklist](docs/DB6_ROLLOUT_CHECKLIST.md) before upgrading an existing database.

## Quality checks

GitHub Actions runs three independent jobs:

- **Backend:** Ruff linting and Pytest.
- **Data pipeline:** Ruff linting and Pytest.
- **Frontend:** TypeScript validation and Vite production build.

For manual checks, install the development dependencies and run each suite from its project directory:

```powershell
python -m pip install -r backend/requirements-dev.txt -r data_pipeline/requirements-dev.txt

Set-Location backend
python -m ruff check .
python -m pytest -v

Set-Location ../data_pipeline
python -m ruff check .
python -m pytest -v

Set-Location ../frontend
npm ci
npm run build
```

SQL Server integration tests are maintained separately and use dedicated test databases. Read [SQL Server integration testing](docs/SQLSERVER_INTEGRATION_TESTING.md) before running them.

## Repository structure

```text
cho-troi-uit/
├── backend/            # FastAPI application, security, models and tests
├── frontend/           # React + TypeScript application
├── data_pipeline/
│   ├── etl/            # Extract, transform, load and DWH schema
│   ├── analytics/      # SQL analytical queries
│   └── tests/
├── database_scripts/   # Initial schema, seed data and migrations
├── docs/               # API contract, ERD, DWH and operational docs
├── scripts/            # Database and container initialization
└── docker-compose.yml
```

## Documentation

- [API contract](docs/api_contract.md) · [Interactive API docs](http://localhost:8000/docs) when running the backend locally
- [OLTP Entity Relationship Diagram](docs/erd.dbml) · [DWH Star Schema](docs/dwh_star_schema.dbml)
- [DWH SCD Type 2](docs/DWH_SCD2.md) · [ETL automation](docs/ETL_AUTOMATION.md)
- [Docker Compose guide](docs/DOCKER_COMPOSE.md) · [Identity and security](docs/IDENTITY_SECURITY.md)
- [DB6 rollout checklist](docs/DB6_ROLLOUT_CHECKLIST.md) · [SQL Server integration testing](docs/SQLSERVER_INTEGRATION_TESTING.md)

## Project boundaries

- Payments, shipping, and delivery tracking are not integrated; buyer and seller arrange payment and handover outside the platform.
- SCD Type 2 history starts when the feature is enabled. Changes that happened earlier cannot be reconstructed from the current OLTP snapshot.
- The included Docker configuration is intended for local development, not a production security baseline.

---

<div align="center">

**Built by [Hà Văn Nghiệp](https://github.com/Nghiepcoder17v) · UIT**

</div>
