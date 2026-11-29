# FastAPI Shop — Backend API

![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.136-009688?logo=fastapi&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0-D71F00)
![PostgreSQL](https://img.shields.io/badge/Neon_PostgreSQL-Serverless-4169E1?logo=postgresql&logoColor=white)
![PayPal](https://img.shields.io/badge/PayPal-Orders_API_v2-00457C?logo=paypal&logoColor=white)
![Pytest](https://img.shields.io/badge/Tested_with-Pytest-0A9EDC?logo=pytest&logoColor=white)

Production-ready REST API powering **FastAPI Shop** — a full-stack e-commerce platform featuring cloud-native **Neon Serverless PostgreSQL**, **Alembic** schema migrations, **JWT + HttpOnly Cookie + CSRF** authentication, strict **Role-Based Access Control (RBAC)** with a database-enforced single administrator, immutable order snapshots, real **PayPal REST API v2** checkout & webhook verification, **Cloudinary** media storage, and **Redis / Celery** background processing.

---

## Table of Contents

1. [Architectural Overview](#1-architectural-overview)
2. [Directory Structure](#2-directory-structure)
3. [Database Design & Neon PostgreSQL Strategy](#3-database-design--neon-postgresql-strategy)
4. [Security, Authentication & RBAC](#4-security-authentication--rbac)
5. [PayPal REST API v2 Integration](#5-paypal-rest-api-v2-integration)
6. [Redis, Rate Limiting & Celery Workers](#6-redis-rate-limiting--celery-workers)
7. [API Endpoints Reference](#7-api-endpoints-reference)
8. [Environment Variables](#8-environment-variables)
9. [Local Setup, Migrations & Seeding](#9-local-setup-migrations--seeding)
10. [Automated Testing](#10-automated-testing)
11. [Docker & Render Production Deployment](#11-docker--render-production-deployment)

---

## 1. Architectural Overview

The backend follows a strict **layered architecture** to keep HTTP transport, domain rules, and persistence concerns decoupled and independently testable:

```mermaid
flowchart TD
    Req["HTTP Request (Browser Cookie + X-CSRF-Token / Bearer JWT)"]
    MW["Middleware & Guards (CORS, Security Headers, Rate Limiter, Auth/RBAC)"]
    Routes["Routes Layer (app/routes/*) — HTTP Statuses & DTO Serialization"]
    Services["Services Layer (app/services/*) — Business Rules & Transactions"]
    Repos["Repositories Layer (app/repositories/*) — Eager-Loaded Queries (No N+1)"]
    Models["Models Layer (app/models/*) — SQLAlchemy 2.0 Mapped Entities"]
    DB[("Neon Serverless PostgreSQL")]
    Ext["External Integrations (PayPal v2 API, Cloudinary, Redis, SMTP/Celery)"]

    Req --> MW --> Routes --> Services
    Services --> Repos --> Models --> DB
    Services --> Ext
```

### Core Engineering Principles
* **Zero Business Logic in Routes:** Route handlers validate input schemas via Pydantic v2, invoke domain services, and return typed response DTOs.
* **Exact Monetary Arithmetic:** All prices, subtotals, and order totals use `Decimal` (`NUMERIC(10, 2)` in PostgreSQL) with `ROUND_HALF_UP` quantization — eliminating IEEE-754 floating-point drift.
* **N+1 Query Prevention:** Catalog, cart, order history, and Admin CRM aggregations use `joinedload(...)`, batch `IN (...)` lookups, and grouped SQL aggregates.
* **Fail-Fast Production Configuration:** When `APP_ENV=production`, startup immediately rejects missing/SQLite `DATABASE_URL` values, weak `JWT_SECRET_KEY` secrets, or `DEBUG=true`.

---

## 2. Directory Structure

```text
backend/
├── alembic/
│   ├── versions/
│   │   ├── 0001_initial_catalog_schema.py      # Categories & Products (NUMERIC, stock, indexes)
│   │   └── 0002_users_auth_orders_audit.py     # Users, Sessions, Cart, Orders, Webhooks, Audit
│   └── env.py                                  # Uses unpooled Direct URL for safe DDL on Neon
├── app/
│   ├── core/
│   │   ├── dependencies.py                     # JWT extraction, CSRF check, require_admin guard
│   │   ├── exceptions.py                       # Centralized JSON error handlers & security headers
│   │   ├── rate_limit.py                       # Redis sliding-window rate limiter + memory fallback
│   │   └── security.py                         # Argon2id hashing, PyJWT mint/verify, cookie helpers
│   ├── models/                                 # SQLAlchemy 2.0 Declarative models
│   ├── repositories/                           # Database query encapsulation
│   ├── routes/                                 # FastAPI routers (auth, profile, catalog, cart, orders, payments, admin)
│   ├── schemas/                                # Pydantic v2 request/response schemas (extra="forbid")
│   ├── services/                               # Domain services & PayPal / Cloudinary integrations
│   ├── tasks/                                  # Celery app, transactional email tasks & token cleanup
│   ├── config.py                               # Typed environment configuration (pydantic-settings)
│   ├── database.py                             # Engine factory, SSL normalization, connection retry
│   └── main.py                                 # FastAPI lifespan, middleware, routers & /health
├── scripts/
│   ├── migrate_sqlite_to_postgres.py           # Idempotent data migration from legacy SQLite to Postgres
│   └── seed_admin.py                           # Safe CLI provisioning of the single ADMIN account
├── tests/
│   ├── test_stage3_database.py                 # URL normalization, prod guards, Alembic & constraints
│   └── test_backend_full.py                    # Auth, CSRF, RBAC, IDOR, orders, CRM, PayPal & uploads
├── alembic.ini
├── Dockerfile
├── requirements.txt
└── .env.example
```

---

## 3. Database Design & Neon PostgreSQL Strategy

### Pooled vs. Direct Connections on Neon
Neon Serverless PostgreSQL exposes two endpoints per branch:
1. **`DATABASE_URL` (`-pooler` hostname via PgBouncer):** Used by the FastAPI application and Celery workers for scalable runtime traffic (`pool_pre_ping=True`, `pool_recycle=300` to transparently handle Neon scale-to-zero wakeups).
2. **`DATABASE_URL_UNPOOLED` (Direct hostname without `-pooler`):** Automatically selected by `alembic/env.py` and data migration scripts to execute transactional DDL safely without PgBouncer transaction-mode limitations.

### Relational Schema Highlights

| Table | Purpose & Key Constraints |
| :--- | :--- |
| `categories` | Unique `name` and URL-friendly `slug` |
| `products` | `NUMERIC(10, 2)` price (`CHECK price > 0`), `stock >= 0`, `is_available`, `FK categories.id ON DELETE RESTRICT` |
| `users` | Lowercase unique `email`, Argon2id `password_hash`, `role` (`ADMIN` \| `USER`), soft-delete (`is_deleted`, `deleted_at`), email confirmation tokens |
| `refresh_tokens` | SHA-256 `token_hash` (raw tokens are never stored), `jti`, IP, User-Agent, rotation tracking (`replaced_by_jti`), `revoked_at` |
| `cart_items` | Persistent server-side cart per user (`UNIQUE(user_id, product_id)`, `quantity > 0`) |
| `orders` | Unique `order_number`, separated `status` (`PENDING`, `PROCESSING`, `COMPLETED`, `CANCELLED`) and `payment_status` (`PENDING`, `PAID`, `FAILED`, `CANCELLED`, `REFUNDED`), per-user `idempotency_key`, PayPal IDs |
| `order_items` | **Immutable purchase snapshot** (`product_name`, `product_image_url`, `unit_price`, `quantity`, `subtotal`) with `FK products.id ON DELETE SET NULL` — historical receipts remain intact even if catalog items change or are deleted |
| `payment_webhook_events` | Unique PayPal `event_id` ledger guaranteeing idempotent webhook processing |
| `audit_logs` | Immutable audit trail for administrative mutations, security events, and payments |

---

## 4. Security, Authentication & RBAC

* **Password Security:** Hashed with **Argon2id** (`pwdlib[argon2]`). Login performs dummy hash verification on unknown emails to prevent timing-based user enumeration.
* **Dual Token Transport + CSRF Protection:**
  * Issues short-lived `access_token` (default 15m) and rotating `refresh_token` (default 7d, scoped to `Path=/api/auth`) inside **`HttpOnly` cookies**, paired with a readable `shop_csrf_token` cookie verified against the `X-CSRF-Token` header (`secrets.compare_digest`) on all state-changing cookie requests.
  * Also accepts standard `Authorization: Bearer <token>` headers for Swagger UI, CLI tools, and cross-domain clients.
* **Refresh Token Reuse Detection:** Presenting an already-rotated refresh token immediately revokes **all** active sessions for that user.
* **Single Administrator Guarantee (Defense in Depth):**
  1. Public `/api/auth/register` schemas use `extra="forbid"` and hardcode `UserRole.USER` (preventing Mass Assignment).
  2. No API endpoint allows role self-escalation.
  3. A PostgreSQL **partial unique index** (`CREATE UNIQUE INDEX uq_users_single_active_admin ON users (role) WHERE role = 'ADMIN' AND is_deleted = false`) makes creating a second active administrator physically impossible even under concurrent race conditions.
* **Soft Deletion:** Deleting a customer in the CRM sets `is_deleted=True`, revokes all active sessions, and preserves historical `orders` and financial totals.
* **Secure Image Uploads:** Streams uploads in chunks with a hard size cap (`MAX_UPLOAD_SIZE_MB`), verifies binary **magic bytes** (allowing only genuine JPEG, PNG, and WebP signatures — blocking SVG XSS and disguised scripts), and uploads via signed requests to **Cloudinary** in production (preventing data loss on Render's ephemeral filesystem).

---

## 5. PayPal REST API v2 Integration

No payment status is ever trusted from the frontend:

1. **Create Order (`POST /api/payments/paypal/create-order/{order_id}`):** Authenticates server-to-server via OAuth2 (`/v1/oauth2/token`), creates a PayPal v2 Order with `PayPal-Request-Id` idempotency using the exact server-side `Order.total_amount`, and returns the Sandbox approval URL.
2. **Capture Order (`POST /api/payments/paypal/capture/{order_id}`):** Verifies order ownership (anti-IDOR), guards against duplicate captures, executes `POST /v2/checkout/orders/{id}/capture`, validates `status == "COMPLETED"` plus exact currency and decimal amount match, and atomically transitions `payment_status -> PAID` and `status -> PROCESSING`.
3. **Signed Webhooks (`POST /api/payments/paypal/webhook`):** Verifies PayPal transmission headers cryptographically via `/v1/notifications/verify-webhook-signature` and deduplicates deliveries via `payment_webhook_events`.
4. **CRM Separation of Duties:** Administrators manage fulfillment `status` (`PENDING`, `PROCESSING`, `COMPLETED`, `CANCELLED`), but **cannot** manually mark an unpaid order as `PAID` or `COMPLETED`.

---

## 6. Redis, Rate Limiting & Celery Workers

* **Redis (`REDIS_URL`):** Powers sliding-window IP rate limiting on sensitive endpoints (`/api/auth/*`, `/api/profile/*`, `/api/payments/*`) and short-TTL caching for public catalog/category reads (automatically invalidated upon any Admin CRUD mutation). If `REDIS_URL` is omitted or unreachable, the store seamlessly falls back to thread-safe in-memory structures.
* **Celery (`CELERY_ENABLED`):** Executes asynchronous email notifications (welcome/verify email, email-change confirmation, order creation, order status updates) and periodic cleanup of expired refresh tokens (`Celery Beat`). When `CELERY_ENABLED=false` (e.g., on Render Free tier without a paid Background Worker), tasks automatically execute via FastAPI `BackgroundTasks`.

---

## 7. API Endpoints Reference

| Group | Method & Path | Access | Description |
| :--- | :--- | :--- | :--- |
| **System** | `GET /health` | Public | Live DB ping (`SELECT 1`), environment, and SQL dialect |
| **Catalog** | `GET /api/products` | Public | Search, category/price filter, sorting, and pagination |
| **Catalog** | `GET /api/products/{id}` | Public | Detailed product information & stock |
| **Catalog** | `GET /api/categories` | Public | Cached list of product categories |
| **Auth** | `POST /api/auth/register` | Public (RL) | Register `USER`, set cookies, send verification link |
| **Auth** | `POST /api/auth/login` | Public (RL) | Authenticate user and issue session tokens |
| **Auth** | `POST /api/auth/refresh` | Cookie/Token | Rotate refresh token and issue new access token |
| **Auth** | `POST /api/auth/logout` | Authenticated | Revoke current refresh token and clear cookies |
| **Auth** | `POST /api/auth/logout-all` | Authenticated | Terminate all active sessions across devices |
| **Auth** | `GET /api/auth/me` | Authenticated | Current user profile & role |
| **Auth** | `GET /api/auth/sessions` | Authenticated | List active refresh sessions |
| **Auth** | `DELETE /api/auth/sessions/{id}` | Authenticated | Revoke a specific session (owner-checked) |
| **Auth** | `POST /api/auth/verify-email` | Public | Confirm registration or pending email change token |
| **Profile** | `GET / PUT /api/profile` | Authenticated | View summary stats or update full name |
| **Profile** | `POST /api/profile/change-email` | Authenticated | Request email change with confirmation link |
| **Profile** | `POST /api/profile/change-password` | Authenticated | Change password & revoke other sessions |
| **Cart** | `POST /api/cart`, `/add`, `/update`, `/remove/{id}` | Guest / Auth | Server-validated cart pricing & stock checks |
| **Cart** | `GET /api/cart/me`, `POST /api/cart/sync`, `DELETE /api/cart/clear` | Authenticated | Persistent PostgreSQL cart & guest-cart merge on login |
| **Orders** | `POST /api/orders` | Authenticated | Transactional order creation (`FOR UPDATE` + `Idempotency-Key`) |
| **Orders** | `GET /api/orders/my`, `GET /api/orders/my/{id}` | Authenticated | Owner-scoped purchase history & receipt details |
| **Orders** | `POST /api/orders/my/{id}/cancel`, `/reorder` | Authenticated | Self-cancel unpaid order (restores stock) or reorder items |
| **Payments** | `GET /api/payments/paypal/config` | Public | PayPal mode, currency, and readiness status |
| **Payments** | `POST /api/payments/paypal/create-order/{id}` | Authenticated | Create PayPal Sandbox order & get approval redirect URL |
| **Payments** | `POST /api/payments/paypal/capture/{id}` | Authenticated | Server-side capture, amount verification & `PAID` transition |
| **Payments** | `POST /api/payments/paypal/cancel/{id}` | Authenticated | Record buyer-cancelled PayPal checkout |
| **Payments** | `POST /api/payments/paypal/webhook` | PayPal Signed | Signature-verified asynchronous webhook handler |
| **Admin CRM** | `GET /api/admin/dashboard` | `ADMIN` only | Live PostgreSQL KPIs, revenue, recent users & orders |
| **Admin CRM** | `GET / DELETE /api/admin/users`, `GET /users/{id}` | `ADMIN` only | Search/filter users, inspect ordered products, soft-delete |
| **Admin CRM** | `CRUD /api/admin/products`, `/categories` | `ADMIN` only | Full catalog management with automatic cache invalidation |
| **Admin CRM** | `POST /api/admin/uploads/image` | `ADMIN` only | Magic-byte validated image upload (Cloudinary / dev local) |
| **Admin CRM** | `GET /api/admin/orders`, `PATCH /orders/{id}/status` | `ADMIN` only | Order fulfillment workflow management |

---

## 8. Environment Variables

Copy `.env.example` to `.env` and configure (never commit `.env`):

| Variable | Required in Prod | Description |
| :--- | :---: | :--- |
| `APP_ENV` | Yes | `development` \| `testing` \| `production` |
| `DEBUG` | No | `false` (automatically forced `false` in `production`) |
| `PORT` | No | HTTP bind port (default `8000`; Render injects `$PORT`) |
| `DATABASE_URL` | **Yes** | Neon **Pooled** PostgreSQL URL (`...-pooler...neon.tech/neondb?sslmode=require`) |
| `DATABASE_URL_UNPOOLED` | **Yes** | Neon **Direct** PostgreSQL URL (no `-pooler`) for Alembic migrations |
| `JWT_SECRET_KEY` | **Yes** | Cryptographic secret (`>= 32` chars; `secrets.token_hex(32)`) |
| `CORS_ORIGINS` | **Yes** | Comma-separated allowed frontend origins |
| `FRONTEND_URL` | **Yes** | Base frontend URL for PayPal return/cancel & email confirmation links |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | Seed script | Credentials used by `python -m scripts.seed_admin` |
| `PAYPAL_MODE` | Yes | `sandbox` or `live` |
| `PAYPAL_CLIENT_ID` / `PAYPAL_CLIENT_SECRET` | Yes (for payments) | PayPal REST App credentials |
| `PAYPAL_WEBHOOK_ID` | Optional | Webhook ID from PayPal Developer Dashboard |
| `STORAGE_BACKEND` | Recommended | `cloudinary` in production (`local` in development) |
| `CLOUDINARY_CLOUD_NAME` / `API_KEY` / `API_SECRET` | If Cloudinary | Cloudinary account credentials |
| `REDIS_URL` | Optional | `redis://...` or `rediss://...` (Render Key Value / Docker Redis) |
| `CELERY_ENABLED` | Optional | `true` when running a dedicated Celery worker, else `false` |

---

## 9. Local Setup, Migrations & Seeding

```bash
cd backend
python -m venv venv
# Windows:
venv\Scripts\activate
# macOS / Linux:
# source venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

Apply schema migrations, optionally migrate legacy SQLite catalog rows, seed the single administrator, and start Uvicorn:

```bash
# 1. Apply Alembic migrations to PostgreSQL
python -m alembic upgrade head

# 2. (Optional) Idempotently import existing categories & products from shop.db
python -m scripts.migrate_sqlite_to_postgres

# 3. Provision the single ADMIN account from ADMIN_EMAIL / ADMIN_PASSWORD
python -m scripts.seed_admin

# 4. Run development server (http://localhost:8000 | Swagger: /api/docs)
python run.py
```

---

## 10. Automated Testing

```bash
cd backend
pytest tests -v
```

The test suite verifies:
* Neon URL SSL normalization and strict rejection of SQLite / weak secrets in `production`;
* Full `alembic upgrade head` & `alembic downgrade base` lifecycle and PostgreSQL DDL generation;
* Database-level single-admin partial unique index enforcement;
* Registration, Argon2id login, `HttpOnly` cookies, `X-CSRF-Token` validation, refresh rotation, and mass-assignment rejection;
* Email change confirmation workflow and password rotation revoking sessions;
* Exact `Decimal` cart math, `Idempotency-Key` order deduplication, historical price snapshots after product edits/deletions, and strict **IDOR** isolation;
* Admin CRM dashboard, soft-delete user preservation, magic-bytes image validation, and PayPal Sandbox OAuth + Order + Capture + signed Webhook idempotency.

---

## 11. Docker & Render Production Deployment

* **Container Image:** Built via `backend/Dockerfile` (`python:3.13-slim`, non-root `appuser`, dynamic `$PORT`, `/health` check).
* **Render Web Service:** Configured in root [`../render.yaml`](../render.yaml):
  * **Build Command:** `pip install --upgrade pip && pip install -r requirements.txt && alembic upgrade head`
  * **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers`
  * **Health Check Path:** `/health` (returns `200 OK` with `"dialect": "postgresql"` once connected to Neon).
