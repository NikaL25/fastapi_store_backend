from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from .order import OrderResponse


class PayPalConfigResponse(BaseModel):
    configured: bool
    mode: str
    currency: str
    client_id: Optional[str] = None


class PayPalCreateOrderResponse(BaseModel):
    order_id: int
    order_number: str
    paypal_order_id: str
    status: str
    approve_url: Optional[str] = None


class PayPalCaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paypal_order_id: Optional[str] = Field(None, min_length=4, max_length=64)


class PayPalCaptureResponse(BaseModel):
    already_captured: bool = False
    paypal_order_id: str
    paypal_capture_id: Optional[str] = None
    order: OrderResponse
