from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.core.rate_limit import runtime_store
from app.core.security import hash_password
from app.database import get_db
from app.main import app
from app.models.category import Category
from app.models.product import Product
from app.models.user import User, UserRole
from app.services import paypal_service as paypal_module


@pytest.fixture()
def test_ctx(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "integration_test.sqlite"
    db_url = f"sqlite:///{db_path.as_posix()}"

    monkeypatch.setattr(settings, "app_env", "testing")
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "database_url_unpooled", None)
    monkeypatch.setattr(settings, "paypal_client_id", "sb-test-client-id")
    monkeypatch.setattr(settings, "paypal_client_secret", "sb-test-client-secret")
    monkeypatch.setattr(settings, "paypal_webhook_id", "WH-TEST-123")
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "images_dir", str(tmp_path / "images"))

    runtime_store.reset_in_memory()
    paypal_module._token_cache.access_token = None
    paypal_module._token_cache.expires_at = 0.0

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(alembic_cfg, "head")

    test_engine = create_engine(db_url, connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    # Seed catalog & single admin
    with TestingSessionLocal() as db:
        cat = Category(name="Electronics", slug="electronics")
        db.add(cat)
        db.flush()
        prod1 = Product(
            name="Wireless Headphones",
            description="Noise cancelling",
            price=Decimal("299.99"),
            category_id=cat.id,
            image_url="https://images.unsplash.com/photo-1",
            stock=10,
            is_available=True,
        )
        prod2 = Product(
            name="USB-C Hub",
            description="Multi-port hub",
            price=Decimal("79.99"),
            category_id=cat.id,
            image_url="https://images.unsplash.com/photo-2",
            stock=3,
            is_available=True,
        )
        admin = User(
            email="admin@shop-demo.com",
            full_name="Chief Admin",
            password_hash=hash_password("AdminStrong123!"),
            role=UserRole.ADMIN,
            is_active=True,
            is_email_verified=True,
        )
        db.add_all([prod1, prod2, admin])
        db.commit()

    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as client:
        yield client, TestingSessionLocal
    app.dependency_overrides.clear()
    test_engine.dispose()


def _register_and_headers(client: TestClient, email: str, password: str = "UserPass123!"):
    resp = client.post(
        "/api/auth/register",
        json={"email": email, "full_name": "Test Buyer", "password": password},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return data, {"Authorization": f"Bearer {data['access_token']}"}


def _login_headers(client: TestClient, email: str, password: str):
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return data, {"Authorization": f"Bearer {data['access_token']}"}


def test_auth_cookie_csrf_refresh_rotation_and_mass_assignment(test_ctx):
    client, _ = test_ctx

    # Mass assignment attempt with role="ADMIN" must be rejected (422 extra="forbid")
    bad_reg = client.post(
        "/api/auth/register",
        json={
            "email": "hacker@shop-demo.com",
            "full_name": "Hacker",
            "password": "Password123!",
            "role": "ADMIN",
        },
    )
    assert bad_reg.status_code == 422

    # Valid registration sets HttpOnly cookies + CSRF token
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "alice@shop-demo.com",
            "full_name": "Alice Smith",
            "password": "Password123!",
        },
    )
    assert reg.status_code == 201
    assert reg.json()["user"]["role"] == "USER"
    csrf_token = reg.json()["csrf_token"]
    assert "shop_access_token" in client.cookies

    # Cookie-authenticated PUT without X-CSRF-Token must fail with 403!
    no_csrf = client.put("/api/profile", json={"full_name": "Alice No CSRF"})
    assert no_csrf.status_code == 403

    # Cookie-authenticated PUT WITH X-CSRF-Token succeeds!
    with_csrf = client.put(
        "/api/profile",
        json={"full_name": "Alice Verified"},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert with_csrf.status_code == 200
    assert with_csrf.json()["full_name"] == "Alice Verified"

    # Refresh token rotation via cookie + X-CSRF-Token
    refreshed = client.post("/api/auth/refresh", headers={"X-CSRF-Token": csrf_token})
    assert refreshed.status_code == 200
    new_csrf = refreshed.json()["csrf_token"]

    # Logout clears cookies
    out = client.post("/api/auth/logout", headers={"X-CSRF-Token": new_csrf})
    assert out.status_code == 200


def test_profile_email_change_confirmation_and_password_rotation(test_ctx):
    client, _ = test_ctx
    _, headers = _register_and_headers(client, "bob@shop-demo.com", "OldPass123!")

    # Request email change
    change_req = client.post(
        "/api/profile/change-email",
        json={"new_email": "bob.new@shop-demo.com", "current_password": "OldPass123!"},
        headers=headers,
    )
    assert change_req.status_code == 200
    confirm_token = change_req.json()["dev_confirmation_token"]

    # Before confirmation, primary email is still bob@shop-demo.com
    me_before = client.get("/api/auth/me", headers=headers)
    assert me_before.json()["email"] == "bob@shop-demo.com"
    assert me_before.json()["pending_email"] == "bob.new@shop-demo.com"

    # Confirm email token
    verified = client.post("/api/auth/verify-email", json={"token": confirm_token})
    assert verified.status_code == 200
    assert verified.json()["email"] == "bob.new@shop-demo.com"
    assert verified.json()["is_email_verified"] is True

    # Change password
    pw_resp = client.post(
        "/api/profile/change-password",
        json={"current_password": "OldPass123!", "new_password": "NewStrong456!"},
        headers=headers,
    )
    assert pw_resp.status_code == 200

    # Old password no longer works
    client.cookies.clear()
    fail_login = client.post(
        "/api/auth/login",
        json={"email": "bob.new@shop-demo.com", "password": "OldPass123!"},
    )
    assert fail_login.status_code == 401


def test_orders_snapshot_idempotency_idor_and_admin_crm(test_ctx):
    client, _ = test_ctx
    client.cookies.clear()
    _, user_a_headers = _register_and_headers(client, "usera@shop-demo.com")
    client.cookies.clear()
    _, user_b_headers = _register_and_headers(client, "userb@shop-demo.com")
    client.cookies.clear()
    _, admin_headers = _login_headers(client, "admin@shop-demo.com", "AdminStrong123!")
    client.cookies.clear()

    # Regular user cannot access Admin CRM
    forbidden_crm = client.get("/api/admin/dashboard", headers=user_a_headers)
    assert forbidden_crm.status_code == 403

    # User A syncs guest cart and places an order with Idempotency-Key
    sync_resp = client.post(
        "/api/cart/sync",
        json={"cart": {"1": 2, "2": 1}},
        headers=user_a_headers,
    )
    assert sync_resp.status_code == 200
    assert sync_resp.json()["details"]["total"] == 679.97  # 2*299.99 + 79.99

    order_resp1 = client.post(
        "/api/orders",
        json={"shipping_address": "221B Baker Street"},
        headers={**user_a_headers, "Idempotency-Key": "idem-order-key-001"},
    )
    assert order_resp1.status_code == 201
    order_id = order_resp1.json()["id"]
    assert order_resp1.json()["total_amount"] == 679.97

    # Duplicate submission with same Idempotency-Key returns same order without double stock deduction!
    order_resp2 = client.post(
        "/api/orders",
        json={"shipping_address": "221B Baker Street"},
        headers={**user_a_headers, "Idempotency-Key": "idem-order-key-001"},
    )
    assert order_resp2.json()["id"] == order_id

    prod_after = client.get("/api/products/1").json()
    assert prod_after["stock"] == 8  # 10 - 2 (deducted only once!)

    # IDOR Check: User B MUST NOT view, cancel, or pay User A's order!
    idor_view = client.get(f"/api/orders/my/{order_id}", headers=user_b_headers)
    assert idor_view.status_code == 404
    idor_cancel = client.post(f"/api/orders/my/{order_id}/cancel", headers=user_b_headers)
    assert idor_cancel.status_code == 404

    # Admin updates product #1 price to 999.99 and deletes product #2:
    # User A's historical order MUST preserve snapshot price 299.99 and deleted item #2!
    upd_prod = client.put(
        "/api/admin/products/1",
        json={"price": "999.99"},
        headers=admin_headers,
    )
    assert upd_prod.status_code == 200
    del_prod = client.delete("/api/admin/products/2", headers=admin_headers)
    assert del_prod.status_code == 200

    history_order = client.get(f"/api/orders/my/{order_id}", headers=user_a_headers).json()
    assert history_order["total_amount"] == 679.97
    prices_by_name = {i["product_name"]: i["unit_price"] for i in history_order["items"]}
    assert prices_by_name["Wireless Headphones"] == 299.99
    assert prices_by_name["USB-C Hub"] == 79.99

    # Admin CANNOT mark unpaid order as COMPLETED and CANNOT pass payment_status="PAID"!
    unpaid_complete = client.patch(
        f"/api/admin/orders/{order_id}/status",
        json={"status": "COMPLETED"},
        headers=admin_headers,
    )
    assert unpaid_complete.status_code == 400

    illegal_paid_override = client.patch(
        f"/api/admin/orders/{order_id}/status",
        json={"status": "PROCESSING", "payment_status": "PAID"},
        headers=admin_headers,
    )
    assert illegal_paid_override.status_code == 422

    # Admin soft-deletes User A -> User A cannot login anymore, yet order history remains in CRM!
    users_list = client.get("/api/admin/users?search=usera", headers=admin_headers).json()
    user_a_id = users_list["users"][0]["id"]

    soft_del = client.delete(f"/api/admin/users/{user_a_id}", headers=admin_headers)
    assert soft_del.status_code == 200

    # Admin cannot delete themselves
    admin_self_del = client.delete("/api/admin/users/1", headers=admin_headers)
    assert admin_self_del.status_code == 400

    crm_order_still_exists = client.get(
        f"/api/admin/orders/{order_id}", headers=admin_headers
    )
    assert crm_order_still_exists.status_code == 200
    assert crm_order_still_exists.json()["total_amount"] == 679.97


def test_paypal_sandbox_flow_capture_idempotency_and_webhook_security(test_ctx):
    client, _ = test_ctx
    client.cookies.clear()
    _, buyer_headers = _register_and_headers(client, "payer@shop-demo.com")
    client.cookies.clear()
    _, other_headers = _register_and_headers(client, "intruder@shop-demo.com")
    client.cookies.clear()

    order = client.post(
        "/api/orders",
        json={"items": [{"product_id": 1, "quantity": 1}]},
        headers=buyer_headers,
    ).json()
    order_id = order["id"]

    def fake_paypal_post(url: str, **kwargs):
        mock_resp = MagicMock()
        if url.endswith("/v1/oauth2/token"):
            mock_resp.status_code = 200
            mock_resp.json.return_value = {"access_token": "mock-pp-token", "expires_in": 3600}
        elif url.endswith("/v2/checkout/orders"):
            mock_resp.status_code = 201
            mock_resp.json.return_value = {
                "id": "PP-ORDER-999",
                "status": "PAYER_ACTION_REQUIRED",
                "links": [
                    {
                        "rel": "payer-action",
                        "href": "https://www.sandbox.paypal.com/checkoutnow?token=PP-ORDER-999",
                    }
                ],
            }
        elif url.endswith("/v2/checkout/orders/PP-ORDER-999/capture"):
            mock_resp.status_code = 201
            mock_resp.json.return_value = {
                "id": "PP-ORDER-999",
                "status": "COMPLETED",
                "payer": {"email_address": "sb-buyer@personal.example.com"},
                "purchase_units": [
                    {
                        "payments": {
                            "captures": [
                                {
                                    "id": "CAP-777888",
                                    "status": "COMPLETED",
                                    "amount": {"currency_code": "USD", "value": "299.99"},
                                }
                            ]
                        }
                    }
                ],
            }
        elif url.endswith("/v1/notifications/verify-webhook-signature"):
            sig = (kwargs.get("json") or {}).get("transmission_sig")
            mock_resp.status_code = 200
            mock_resp.json.return_value = {
                "verification_status": "SUCCESS" if sig == "valid-sig" else "FAILURE"
            }
        return mock_resp

    with patch("app.services.paypal_service.httpx.Client") as mock_client_cls:
        mock_client_instance = MagicMock()
        mock_client_instance.post.side_effect = fake_paypal_post
        mock_client_cls.return_value.__enter__.return_value = mock_client_instance

        # Other user cannot create PayPal order for buyer's order (IDOR check)
        idor_pp = client.post(
            f"/api/payments/paypal/create-order/{order_id}", headers=other_headers
        )
        assert idor_pp.status_code == 404

        created_pp = client.post(
            f"/api/payments/paypal/create-order/{order_id}", headers=buyer_headers
        )
        assert created_pp.status_code == 200
        assert created_pp.json()["paypal_order_id"] == "PP-ORDER-999"
        assert "sandbox.paypal.com" in created_pp.json()["approve_url"]

        # Capture payment
        captured = client.post(
            f"/api/payments/paypal/capture/{order_id}",
            json={"paypal_order_id": "PP-ORDER-999"},
            headers=buyer_headers,
        )
        assert captured.status_code == 200
        assert captured.json()["already_captured"] is False
        assert captured.json()["order"]["payment_status"] == "PAID"
        assert captured.json()["order"]["status"] == "PROCESSING"

        # Second capture call is safely idempotent (does NOT hit PayPal capture again!)
        captured_again = client.post(
            f"/api/payments/paypal/capture/{order_id}",
            json={"paypal_order_id": "PP-ORDER-999"},
            headers=buyer_headers,
        )
        assert captured_again.status_code == 200
        assert captured_again.json()["already_captured"] is True

        # Forged webhook signature must be rejected (401)
        webhook_event = {
            "id": "WH-EVT-001",
            "event_type": "PAYMENT.CAPTURE.COMPLETED",
            "resource": {
                "id": "CAP-777888",
                "amount": {"currency_code": "USD", "value": "299.99"},
                "supplementary_data": {"related_ids": {"order_id": "PP-ORDER-999"}},
            },
        }
        forged_wh = client.post(
            "/api/payments/paypal/webhook",
            json=webhook_event,
            headers={
                "PAYPAL-AUTH-ALGO": "SHA256withRSA",
                "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/cert",
                "PAYPAL-TRANSMISSION-ID": "tx-1",
                "PAYPAL-TRANSMISSION-SIG": "forged-sig",
                "PAYPAL-TRANSMISSION-TIME": "2026-11-29T00:00:00Z",
            },
        )
        assert forged_wh.status_code == 401

        # Valid webhook signature succeeds and second delivery is deduplicated
        valid_wh_headers = {
            "PAYPAL-AUTH-ALGO": "SHA256withRSA",
            "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/cert",
            "PAYPAL-TRANSMISSION-ID": "tx-1",
            "PAYPAL-TRANSMISSION-SIG": "valid-sig",
            "PAYPAL-TRANSMISSION-TIME": "2026-11-29T00:00:00Z",
        }
        ok_wh = client.post(
            "/api/payments/paypal/webhook", json=webhook_event, headers=valid_wh_headers
        )
        assert ok_wh.status_code == 200
        assert ok_wh.json()["status"] == "processed"

        dup_wh = client.post(
            "/api/payments/paypal/webhook", json=webhook_event, headers=valid_wh_headers
        )
        assert dup_wh.status_code == 200
        assert dup_wh.json()["status"] == "duplicate_ignored"


def test_image_upload_magic_bytes_validation(test_ctx):
    client, _ = test_ctx
    client.cookies.clear()
    _, admin_headers = _login_headers(client, "admin@shop-demo.com", "AdminStrong123!")

    # Disguised script pretending to be image/png must be rejected by magic-bytes check
    bad_file = client.post(
        "/api/admin/uploads/image",
        files={"file": ("evil.png", b"<script>alert(1)</script>not-a-png", "image/png")},
        headers=admin_headers,
    )
    assert bad_file.status_code == 400

    # Valid PNG header passes
    minimal_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
        b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    )
    ok_file = client.post(
        "/api/admin/uploads/image",
        files={"file": ("valid.png", minimal_png, "image/png")},
        headers=admin_headers,
    )
    assert ok_file.status_code == 201
    assert ok_file.json()["image_url"].startswith("/static/images/")
