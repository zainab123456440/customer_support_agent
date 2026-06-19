# app/routers/orders.py
from fastapi import APIRouter, HTTPException, Query
from typing import Optional
import logging

from ..services.shopify import shopify_service
from ..models.order import Order, OrderResponse, OrderListResponse, Money
from ..models.common import ErrorResponse, PaginationMeta
from decimal import Decimal

logger = logging.getLogger("hopify.routers.orders")

router = APIRouter()


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def _normalize_order_id(order_id: str) -> str:
    """Strip leading '#' — consistent with ChatRequest and RefundRequest validators."""
    return order_id.lstrip("#").strip()


def _check_order_ownership(order: Order, customer_id: Optional[str]) -> None:
    """
    Raise 403 if customer_id is provided but doesn't match the order's customer.
    FIX: original caught this inside a broad except Exception which meant a
    403 was silently converted to a 500.
    """
    if customer_id and order.customer and order.customer.id != customer_id:
        raise HTTPException(status_code=403, detail="You do not have access to this order.")


# ---------------------------------------------------------------------------
# GET /  — list orders for a customer
# FIX: must be defined BEFORE /{order_id} to avoid FastAPI treating
#      '/' as a literal order_id of empty string, which causes a 422.
# ---------------------------------------------------------------------------

@router.get(
    "/",
    response_model=OrderListResponse,
    summary="List recent orders for a customer",
)
async def list_orders(
    customer_id: str = Query(..., min_length=1, description="Shopify customer ID"),
    limit: int = Query(5, ge=1, le=50, description="Number of orders to return (max 50)"),
    page: int = Query(1, ge=1, description="Page number for pagination"),
):
    """
    Returns the most recent orders for the given customer.

    FIX: limit had no upper bound — a caller could request thousands of orders.
    FIX: raw exception message was leaked to client on failure.
    FIX: response was an untyped dict — now returns OrderListResponse.
    """
    try:
        orders_raw = await shopify_service.get_customer_orders(customer_id, limit=limit)
    except Exception as e:
        logger.error(f"Failed to list orders for customer {customer_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve orders. Please try again.")

    orders = [Order(**o) if isinstance(o, dict) else o for o in (orders_raw or [])]

    return OrderListResponse(
        success=True,
        message=f"Found {len(orders)} order(s).",
        data=orders,
        count=len(orders),
    )


# ---------------------------------------------------------------------------
# GET /{order_id}  — single order lookup
# ---------------------------------------------------------------------------

@router.get(
    "/{order_id}",
    response_model=OrderResponse,
    summary="Get a single order by ID",
    responses={
        404: {"model": ErrorResponse, "description": "Order not found"},
        403: {"model": ErrorResponse, "description": "Order belongs to a different customer"},
    },
)
async def get_order(
    order_id: str,
    customer_id: Optional[str] = Query(None, description="If provided, verifies the order belongs to this customer"),
):
    """
    Fetch full details for a single order.

    FIX: broad `except Exception` was catching 404/403 HTTPExceptions and
    re-raising them as 500s, hiding the real error from the client.

    FIX: customer ownership check now happens on the typed Order model
    (order.customer.id) instead of a raw dict traversal (order.get("customer", {}).get("id")).
    """
    order_id = _normalize_order_id(order_id)

    # --- Fetch ------------------------------------------------------------------
    try:
        order_raw = await shopify_service.get_order(order_id)
    except Exception as e:
        logger.error(f"shopify_service.get_order failed for {order_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve order. Please try again.")

    # --- 404 --------------------------------------------------------------------
    if not order_raw:
        raise HTTPException(status_code=404, detail=f"No order found with ID {order_id}.")

    # --- Parse into typed model -------------------------------------------------
    order = Order(**order_raw) if isinstance(order_raw, dict) else order_raw

    # --- Ownership check --------------------------------------------------------
    # FIX: called after the broad try/except so 403 is never swallowed as 500
    _check_order_ownership(order, customer_id)

    return OrderResponse(
        success=True,
        message="Order retrieved successfully.",
        data=order,
    )


# ---------------------------------------------------------------------------
# GET /{order_id}/tracking  — convenience endpoint
# ---------------------------------------------------------------------------

@router.get(
    "/{order_id}/tracking",
    summary="Get tracking information for an order",
    responses={
        404: {"model": ErrorResponse, "description": "Order or tracking not found"},
    },
)
async def get_order_tracking(
    order_id: str,
    customer_id: Optional[str] = Query(None),
):
    """
    Returns the tracking number, carrier, and URL for a fulfilled order.
    Saves the frontend from fetching the full order just to show a tracking link.
    """
    order_id = _normalize_order_id(order_id)

    try:
        order_raw = await shopify_service.get_order(order_id)
    except Exception as e:
        logger.error(f"Tracking fetch failed for order {order_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve tracking information.")

    if not order_raw:
        raise HTTPException(status_code=404, detail=f"No order found with ID {order_id}.")

    order = Order(**order_raw) if isinstance(order_raw, dict) else order_raw
    _check_order_ownership(order, customer_id)

    tracking = order.tracking_info  # uses the property added in order.py
    if not tracking:
        raise HTTPException(
            status_code=404,
            detail="No tracking information is available for this order yet.",
        )

    return {
        "order_id": order_id,
        "order_name": order.name,
        "tracking_number": tracking.number,
        "carrier": tracking.company,
        "tracking_url": tracking.url,
        "fulfillment_status": order.fulfillment_status,
        "delivered_at": order.delivered_at,
    }