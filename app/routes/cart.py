from __future__ import annotations

from typing import Dict, Optional

from fastapi import APIRouter, Body, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..core.dependencies import get_current_user, get_current_user_optional
from ..database import get_db
from ..models.user import User
from ..schemas.cart import CartItemCreate, CartItemUpdate, CartResponse
from ..services.cart_service import CartService

router = APIRouter(
    prefix="/api/cart",
    tags=["cart"],
)


class AddToCartRequest(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0, le=999)
    cart: Dict[int, int] = Field(default_factory=dict)


class UpdateCartRequest(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0, le=999)
    cart: Dict[int, int] = Field(default_factory=dict)


class RemoveFromCartRequest(BaseModel):
    cart: Dict[int, int] = Field(default_factory=dict)


class SyncCartRequest(BaseModel):
    cart: Dict[int, int] = Field(default_factory=dict)


@router.get("/me", status_code=status.HTTP_200_OK)
def get_my_persistent_cart(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    service = CartService(db)
    cart_map = service.get_user_cart_map(current_user.id)
    details = service.get_cart_details(cart_map)
    return {"cart": cart_map, "details": details}


@router.post("/sync", status_code=status.HTTP_200_OK)
def sync_cart_on_login(
    request: SyncCartRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    service = CartService(db)
    details = service.sync_guest_cart(current_user, request.cart)
    cart_map = service.get_user_cart_map(current_user.id)
    return {"cart": cart_map, "details": details}


@router.delete("/clear", status_code=status.HTTP_200_OK)
def clear_my_cart(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    CartService(db).clear_user_cart(current_user.id)
    return {"cart": {}}


@router.post("/add", status_code=status.HTTP_200_OK)
def add_to_cart(
    request: AddToCartRequest,
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    service = CartService(db)
    item = CartItemCreate(product_id=request.product_id, quantity=request.quantity)
    updated_cart = service.add_to_cart(request.cart, item, user=current_user)
    return {"cart": updated_cart}


@router.post("", response_model=CartResponse, status_code=status.HTTP_200_OK)
def get_cart(
    cart_data: Dict[int, int] = Body(default_factory=dict),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    service = CartService(db)
    return service.get_cart_details(cart_data, user=current_user)


@router.put("/update", status_code=status.HTTP_200_OK)
def update_cart_item(
    request: UpdateCartRequest,
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    service = CartService(db)
    item = CartItemUpdate(product_id=request.product_id, quantity=request.quantity)
    updated_cart = service.update_cart_item(request.cart, item, user=current_user)
    return {"cart": updated_cart}


@router.delete("/remove/{product_id}", status_code=status.HTTP_200_OK)
def remove_from_cart(
    product_id: int,
    request: Optional[RemoveFromCartRequest] = Body(default=None),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    service = CartService(db)
    incoming_cart = request.cart if request is not None else {}
    updated_cart = service.remove_from_cart(incoming_cart, product_id, user=current_user)
    return {"cart": updated_cart}
