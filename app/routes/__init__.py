from .admin import router as admin_router
from .auth import router as auth_router
from .cart import router as cart_router
from .categories import router as categories_router
from .orders import router as orders_router
from .payments import router as payments_router
from .products import router as products_router
from .profile import router as profile_router

__all__ = [
    "admin_router",
    "auth_router",
    "cart_router",
    "categories_router",
    "orders_router",
    "payments_router",
    "products_router",
    "profile_router",
]
