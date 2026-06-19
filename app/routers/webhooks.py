# app/routers/webhooks.py
from fastapi import APIRouter, Request, HTTPException, BackgroundTasks, Header
from fastapi.responses import JSONResponse
from typing import Optional
import hashlib
import hmac
import base64
import logging
import json

from ..services.shopify import shopify_service
from ..services.supabase import supabase_service
from ..config import settings

logger = logging.getLogger("hopify.routers.webhooks")

router = APIRouter()


# ---------------------------------------------------------------------------
# WEBHOOK SIGNATURE VERIFICATION
# ---------------------------------------------------------------------------
# Shopify signs every webhook with HMAC-SHA256 using your webhook secret.
# Without this check, ANYONE on the internet can POST fake order/refund
# events to your server and trigger your business logic.
#
# Shopify docs: https://shopify.dev/docs/api/admin-rest/latest/resources/webhook
# ---------------------------------------------------------------------------

async def verify_shopify_webhook(request: Request) -> bytes:
    """
    Verify the HMAC-SHA256 signature Shopify sends in X-Shopify-Hmac-Sha256.

    CRITICAL: We must read the raw bytes BEFORE parsing JSON.
    If you call request.json() first, the body stream is consumed and
    the HMAC will always fail because it's computed on the raw body.

    Returns the raw body bytes so callers don't have to read the stream again.
    Raises HTTP 401 if the signature is missing or invalid.
    """
    # Read raw body first — stream can only be consumed once
    raw_body = await request.body()

    shopify_hmac = request.headers.get("X-Shopify-Hmac-Sha256")
    if not shopify_hmac:
        logger.warning("Webhook received without X-Shopify-Hmac-Sha256 header")
        raise HTTPException(status_code=401, detail="Missing webhook signature.")

    # Compute expected HMAC
    secret = settings.SHOPIFY_WEBHOOK_SECRET.encode("utf-8")
    computed = base64.b64encode(
        hmac.new(secret, raw_body, hashlib.sha256).digest()
    ).decode("utf-8")

    # Use hmac.compare_digest to prevent timing attacks
    if not hmac.compare_digest(computed, shopify_hmac):
        logger.warning("Webhook signature mismatch — possible spoofed request")
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")

    return raw_body


def _parse_body(raw_body: bytes) -> dict:
    """Parse raw bytes to dict. Returns empty dict on invalid JSON."""
    try:
        return json.loads(raw_body)
    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse webhook body as JSON: {e}")
        return {}


# ---------------------------------------------------------------------------
# BACKGROUND TASK HELPERS
# Defined separately so they can be tested independently and so failures
# don't affect the 200 response Shopify expects within 5 seconds.
# ---------------------------------------------------------------------------

async def _process_order_created(data: dict) -> None:
    """Log new order and sync to Supabase."""
    order_id = data.get("id", "unknown")
    try:
        await supabase_service.log_order_event(
            event_type="order_created",
            data={
                "order_id":          str(order_id),
                "order_name":        data.get("name"),
                "email":             data.get("email"),
                "financial_status":  data.get("financial_status"),
                "total_price":       data.get("total_price"),
                "currency":          data.get("currency"),
                "line_items_count":  len(data.get("line_items", [])),
            },
        )
        logger.info(f"order_created logged | order_id={order_id}")
    except Exception as e:
        # Background tasks must not raise — log and swallow
        logger.error(f"Failed to process order_created for {order_id}: {e}", exc_info=True)


async def _process_order_updated(data: dict) -> None:
    """Sync updated order state — fulfillment status, tracking, etc."""
    order_id = data.get("id", "unknown")
    try:
        await supabase_service.log_order_event(
            event_type="order_updated",
            data={
                "order_id":             str(order_id),
                "fulfillment_status":   data.get("fulfillment_status"),
                "financial_status":     data.get("financial_status"),
                "updated_at":           data.get("updated_at"),
            },
        )
        logger.info(f"order_updated logged | order_id={order_id}")
    except Exception as e:
        logger.error(f"Failed to process order_updated for {order_id}: {e}", exc_info=True)


async def _process_fulfillment_updated(data: dict) -> None:
    """
    Capture delivery status changes from the carrier.
    When status becomes 'delivered', stamp delivered_at on the order
    so the refund eligibility window calculation works correctly.
    """
    order_id   = data.get("order_id", "unknown")
    status     = data.get("shipment_status")
    updated_at = data.get("updated_at")
    try:
        await supabase_service.log_order_event(
            event_type="fulfillment_updated",
            data={
                "order_id":        str(order_id),
                "shipment_status": status,
                "tracking_number": data.get("tracking_number"),
                "updated_at":      updated_at,
            },
        )
        # If delivered, patch delivered_at on the order record
        if status == "delivered":
            await supabase_service.log_order_event(
                event_type="order_delivered",
                data={"order_id": str(order_id), "delivered_at": updated_at},
            )
            logger.info(f"order_delivered stamped | order_id={order_id}")
    except Exception as e:
        logger.error(f"Failed to process fulfillment_updated for {order_id}: {e}", exc_info=True)


async def _process_refund_created(data: dict) -> None:
    """Log a Shopify-side refund (may have been created outside our agent)."""
    refund_id = data.get("id", "unknown")
    order_id  = data.get("order_id", "unknown")
    try:
        transactions = data.get("transactions", [])
        amount = transactions[0].get("amount") if transactions else data.get("amount", "0")

        await supabase_service.log_order_event(
            event_type="refund_created",
            data={
                "refund_id":  str(refund_id),
                "order_id":   str(order_id),
                "amount":     amount,
                "created_at": data.get("created_at"),
                "note":       data.get("note"),
            },
        )
        logger.info(f"refund_created logged | refund_id={refund_id} order_id={order_id}")
    except Exception as e:
        logger.error(f"Failed to process refund_created for {refund_id}: {e}", exc_info=True)


# ---------------------------------------------------------------------------
# WEBHOOK ROUTES
#
# All routes follow the same pattern:
#   1. verify_shopify_webhook()  — authenticate before touching the body
#   2. Parse body from the already-read raw bytes
#   3. Dispatch processing to a background task
#   4. Return 200 immediately — Shopify retries if it doesn't get 200 fast
# ---------------------------------------------------------------------------

@router.post(
    "/orders/create",
    summary="Shopify order/create webhook",
    status_code=200,
)
async def order_created(request: Request, background_tasks: BackgroundTasks):
    raw_body = await verify_shopify_webhook(request)   # FIX: was commented out
    data = _parse_body(raw_body)
    background_tasks.add_task(_process_order_created, data)
    return JSONResponse({"status": "accepted"})


@router.post(
    "/orders/updated",
    summary="Shopify order/updated webhook",
    status_code=200,
)
async def order_updated(request: Request, background_tasks: BackgroundTasks):
    # FIX: was silently returning {"status": "received"} with no processing
    raw_body = await verify_shopify_webhook(request)
    data = _parse_body(raw_body)
    background_tasks.add_task(_process_order_updated, data)
    return JSONResponse({"status": "accepted"})


@router.post(
    "/fulfillments/updated",
    summary="Shopify fulfillments/update webhook",
    status_code=200,
)
async def fulfillment_updated(request: Request, background_tasks: BackgroundTasks):
    """
    Tracks carrier delivery status changes.
    Stamps delivered_at when shipment_status becomes 'delivered' —
    required for the refund 30-day window to work correctly.
    """
    raw_body = await verify_shopify_webhook(request)
    data = _parse_body(raw_body)
    background_tasks.add_task(_process_fulfillment_updated, data)
    return JSONResponse({"status": "accepted"})


@router.post(
    "/refunds/create",
    summary="Shopify refunds/create webhook",
    status_code=200,
)
async def refund_created(request: Request, background_tasks: BackgroundTasks):
    # FIX: was silently returning {"status": "received"} with no processing
    raw_body = await verify_shopify_webhook(request)
    data = _parse_body(raw_body)
    background_tasks.add_task(_process_refund_created, data)
    return JSONResponse({"status": "accepted"})