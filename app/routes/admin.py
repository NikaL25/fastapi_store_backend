from __future__ import annotations

from typing import Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Query,
    Request,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from ..core.dependencies import require_admin
from ..core.rate_limit import get_client_ip
from ..database import get_db
from ..models.audit import AuditLog
from ..models.order import OrderStatus, PaymentStatus
from ..models.user import User, UserRole
from ..repositories.product_repository import SortOption
from ..schemas.admin import (
    AdminUserDetailResponse,
    AdminUserListResponse,
    DashboardStatsResponse,
    UpdateOrderStatusRequest,
)
from ..schemas.category import CategoryCreate, CategoryResponse, CategoryUpdate
from ..schemas.order import OrderListResponse, OrderResponse
from ..schemas.product import (
    ProductCreate,
    ProductListResponse,
    ProductResponse,
    ProductUpdate,
)
from ..services.admin_service import AdminService
from ..services.category_service import CategoryService
from ..services.notification_service import dispatch_async_task
from ..services.product_service import ProductService
from ..services.storage_service import upload_product_image
from ..tasks.email_tasks import send_order_status_email_task

router = APIRouter(
    prefix="/api/admin",
    tags=["admin-crm"],
    dependencies=[Depends(require_admin)],
)


# ---- 6.1 Dashboard ----


@router.get("/dashboard", response_model=DashboardStatsResponse, status_code=status.HTTP_200_OK)
def get_crm_dashboard(db: Session = Depends(get_db)):
    return AdminService(db).get_dashboard_stats()


# ---- 6.2 Users Management ----


@router.get("/users", response_model=AdminUserListResponse, status_code=status.HTTP_200_OK)
def list_crm_users(
    search: Optional[str] = Query(None, max_length=150),
    role: Optional[UserRole] = Query(None),
    include_deleted: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return AdminService(db).list_users(
        search=search,
        role=role,
        include_deleted=include_deleted,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/users/{user_id}",
    response_model=AdminUserDetailResponse,
    status_code=status.HTTP_200_OK,
)
def get_crm_user_detail(user_id: int, db: Session = Depends(get_db)):
    return AdminService(db).get_user_detail(user_id)


@router.delete("/users/{user_id}", status_code=status.HTTP_200_OK)
def delete_crm_user(
    user_id: int,
    request: Request,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    AdminService(db).soft_delete_user(
        admin_user, user_id, ip_address=get_client_ip(request)
    )
    return {"message": "User deactivated (purchase history preserved)."}


# ---- 6.3 Products & Categories CRUD ----


@router.get("/products", response_model=ProductListResponse, status_code=status.HTTP_200_OK)
def list_crm_products(
    search: Optional[str] = Query(None, max_length=150),
    category_id: Optional[int] = Query(None, gt=0),
    sort_by: SortOption = Query("newest"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    return ProductService(db).get_all_products(
        search=search,
        category_id=category_id,
        include_unavailable=True,
        sort_by=sort_by,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/products/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
)
def get_crm_product(product_id: int, db: Session = Depends(get_db)):
    return ProductService(db).get_product_by_id(product_id, include_unavailable=True)


@router.post(
    "/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_crm_product(
    payload: ProductCreate,
    request: Request,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    product = ProductService(db).create_product(payload)
    db.add(
        AuditLog(
            actor_user_id=admin_user.id,
            action="ADMIN_CREATED_PRODUCT",
            entity_type="product",
            entity_id=str(product.id),
            details=product.name,
            ip_address=get_client_ip(request),
        )
    )
    db.commit()
    return product


@router.put(
    "/products/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
)
def update_crm_product(
    product_id: int,
    payload: ProductUpdate,
    request: Request,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    product = ProductService(db).update_product(product_id, payload)
    db.add(
        AuditLog(
            actor_user_id=admin_user.id,
            action="ADMIN_UPDATED_PRODUCT",
            entity_type="product",
            entity_id=str(product.id),
            details=product.name,
            ip_address=get_client_ip(request),
        )
    )
    db.commit()
    return product


@router.delete("/products/{product_id}", status_code=status.HTTP_200_OK)
def delete_crm_product(
    product_id: int,
    request: Request,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    ProductService(db).delete_product(product_id)
    db.add(
        AuditLog(
            actor_user_id=admin_user.id,
            action="ADMIN_DELETED_PRODUCT",
            entity_type="product",
            entity_id=str(product_id),
            ip_address=get_client_ip(request),
        )
    )
    db.commit()
    return {"message": "Product deleted successfully."}


@router.post("/uploads/image", status_code=status.HTTP_201_CREATED)
async def upload_crm_image(file: UploadFile = File(...)):
    image_url = await upload_product_image(file)
    return {"image_url": image_url}


@router.post(
    "/categories",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_crm_category(
    payload: CategoryCreate,
    db: Session = Depends(get_db),
):
    return CategoryService(db).create_category(payload)


@router.put(
    "/categories/{category_id}",
    response_model=CategoryResponse,
    status_code=status.HTTP_200_OK,
)
def update_crm_category(
    category_id: int,
    payload: CategoryUpdate,
    db: Session = Depends(get_db),
):
    return CategoryService(db).update_category(category_id, payload)


@router.delete("/categories/{category_id}", status_code=status.HTTP_200_OK)
def delete_crm_category(category_id: int, db: Session = Depends(get_db)):
    CategoryService(db).delete_category(category_id)
    return {"message": "Category deleted successfully."}


# ---- 6.4 Orders Management ----


@router.get("/orders", response_model=OrderListResponse, status_code=status.HTTP_200_OK)
def list_crm_orders(
    status_filter: Optional[OrderStatus] = Query(None, alias="status"),
    payment_status: Optional[PaymentStatus] = Query(None),
    search: Optional[str] = Query(None, max_length=150),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return AdminService(db).list_orders(
        status_filter=status_filter,
        payment_status_filter=payment_status,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/orders/{order_id}",
    response_model=OrderResponse,
    status_code=status.HTTP_200_OK,
)
def get_crm_order_detail(order_id: int, db: Session = Depends(get_db)):
    return AdminService(db).get_order_detail(order_id)


@router.patch(
    "/orders/{order_id}/status",
    response_model=OrderResponse,
    status_code=status.HTTP_200_OK,
)
def update_crm_order_status(
    order_id: int,
    payload: UpdateOrderStatusRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    order_resp, buyer = AdminService(db).update_order_status(
        admin_user,
        order_id,
        payload,
        ip_address=get_client_ip(request),
    )
    if buyer is not None and not buyer.is_deleted:
        dispatch_async_task(
            background_tasks,
            send_order_status_email_task,
            buyer.email,
            buyer.full_name,
            order_resp.order_number,
            order_resp.status.value,
            order_resp.payment_status.value,
        )
    return order_resp
