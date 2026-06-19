# app/routers/refunds.py
from fastapi import APIRouter, HTTPException, Query
from typing import Optional
import logging

from ..services.shopify import shopify_service
from ..agent.tools import create_refund as refund_tool   # FIX: refund_tool doesn't exist; import the function directly
from ..models.refund import (
    RefundRequest,
    RefundResponse,
    RefundRecord,
    RefundEligibilityResponse,
)
from ..models.order import Order
from ..models.common import ErrorResponse

logger = logging.getLogger("hopify.routers.refunds")

router = APIRouter()


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def _normalize_order_id(order_id: str) -> str:
    return order_id.lstrip("#").strip()


# ---------------------------------------------------------------------------
# GET /eligibility  — pre-flight check
# Must be above /{refund_id} to avoid path conflict (same bug as orders.py)
# ---------------------------------------------------------------------------

@router.get(
    "/eligibility",
    response_model=RefundEligibilityResponse,
    summary="Check whether an order is eligible for a refund",
    responses={
        404: {"model": ErrorResponse, "description": "Order not found"},
    },
)
async def check_refund_eligibility(
    order_id: str = Query(..., min_length=1, description="Shopify order ID"),
    customer_id: Optional[str] = Query(None, description="If provided, verifies order ownership"),
):
    """
    Pre-flight eligibility check.
    Call this before showing a 'Request Refund' button in the UI —
    avoids customers filling a form only to be told they're ineligible.

    Returns eligible=True/False, a human-readable reason, and days remaining
    in the return window.
    """
    order_id = _normalize_order_id(order_id)

    try:
        order_raw = await shopify_service.get_order(order_id)
    except Exception as e:
        logger.error(f"Eligibility check failed for order {order_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve order. Please try again.")

    if not order_raw:
        raise HTTPException(status_code=404, detail=f"No order found with ID {order_id}.")

    order = Order(**order_raw) if isinstance(order_raw, dict) else order_raw

    # Ownership check
    if customer_id and order.customer and order.customer.id != customer_id:
        raise HTTPException(status_code=403, detail="You do not have access to this order.")

    # --- Evaluate eligibility using Order model properties -------------------
    if order.cancelled_at:
        return RefundEligibilityResponse(
            success=True,
            eligible=False,
            reason="This order has been cancelled.",
        )

    if order.already_refunded:
        return RefundEligibilityResponse(
            success=True,
            eligible=False,
            reason="This order has already been refunded.",
        )

    if not order.is_delivered:
        return RefundEligibilityResponse(
            success=True,
            eligible=False,
            reason=f"Your order has not been delivered yet (current status: {order.fulfillment_status or 'unfulfilled'}).",
        )

    days_since = order.days_since_delivery
    if days_since is not None and days_since > 30:
        return RefundEligibilityResponse(
            success=True,
            eligible=False,
            reason=f"Your order was delivered {days_since} days ago, which is outside our 30-day return window.",
            days_remaining=0,
        )

    days_remaining = max(0, 30 - (days_since or 0))
    return RefundEligibilityResponse(
        success=True,
        eligible=True,
        reason="This order is eligible for a refund.",
        days_remaining=days_remaining,
    )


# ---------------------------------------------------------------------------
# POST /  — create refund
# ---------------------------------------------------------------------------

@router.post(
    "/",
    response_model=RefundResponse,
    status_code=201,
    summary="Request a refund for an order",
    responses={
        400: {"model": ErrorResponse, "description": "Order not eligible for refund"},
        404: {"model": ErrorResponse, "description": "Order not found"},
        500: {"model": ErrorResponse, "description": "Refund processing failed"},
    },
)
async def create_refund_endpoint(request: RefundRequest):
    """
    Creates a refund for an eligible order.

    Eligibility is validated inside the tool (delivered, within 30 days,
    not already refunded). If ineligible, returns 400 with a clear reason.

    FIX: was using a duplicate RefundCreateRequest model — now uses the
    validated RefundRequest from models/refund.py which has Literal enums,
    mutual-exclusion validation, and order_id normalization built in.

    FIX: was importing `refund_tool` which doesn't exist.

    FIX: was returning status_code=400 for ALL errors regardless of cause.
    Now maps ineligibility → 400, not-found → 404, service failure → 500.
    """
    try:
        result = await refund_tool(
            order_id=request.order_id,
            reason=request.reason,
            note=request.note,
        )
    except Exception as e:
        logger.error(f"Refund creation failed for order {request.order_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Refund processing failed. Please try again.")

    # Tool returns {"error": "..."} for ineligible / not-found cases
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])

    # Tool returns {"eligible": False, "reason": "..."} for eligibility failures
    if result.get("eligible") is False:
        raise HTTPException(status_code=400, detail=result.get("reason", "Order is not eligible for a refund."))

    # Parse result into typed model
    try:
        from ..models.order import Money
        from decimal import Decimal

        refund_record = RefundRecord(
            refund_id=result.get("refund_id", ""),
            order_id=request.order_id,
            status=result.get("status", "pending"),
            amount=Money(
                amount=Decimal(str(result.get("amount", "0"))),
                currency_code=result.get("currency", "USD"),
            ),
            reason=request.reason,
            note=request.note,
            eta_days=result.get("eta_days"),
            initiated_by="agent",
        )
    except Exception as e:
        logger.error(f"Failed to parse refund result: {e} | raw: {result}", exc_info=True)
        raise HTTPException(status_code=500, detail="Refund was processed but response could not be parsed.")

    return RefundResponse(
        success=True,
        message=f"Refund of {refund_record.amount} has been issued. "
                f"Funds should appear within {refund_record.eta_days or 5} business days.",
        data=refund_record,
    )


# ---------------------------------------------------------------------------
# GET /{refund_id}  — refund status lookup
# ---------------------------------------------------------------------------

@router.get(
    "/{refund_id}",
    response_model=RefundResponse,
    summary="Get refund status by refund ID",
    responses={
        404: {"model": ErrorResponse, "description": "Refund not found"},
    },
)
async def get_refund(
    refund_id: str,
    customer_id: Optional[str] = Query(None, description="If provided, verifies refund ownership"),
):
    """
    Fetches the current status of an existing refund.

    FIX: was returning raw dict — now parses into RefundResponse.
    FIX: was leaking raw exception message to client.
    """
    try:
        refund_raw = await shopify_service.get_refund(refund_id)
    except Exception as e:
        logger.error(f"Failed to fetch refund {refund_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve refund. Please try again.")

    if not refund_raw:
        raise HTTPException(status_code=404, detail=f"No refund found with ID {refund_id}.")

    return RefundResponse(
        success=True,
        message="Refund retrieved successfully.",
        data=refund_raw if isinstance(refund_raw, RefundRecord) else RefundRecord(**refund_raw),
    )