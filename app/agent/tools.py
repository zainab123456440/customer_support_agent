# app/agent/tools.py
from typing import Dict, Any, Optional
import logging
import json
from datetime import datetime, timezone

from ..services.shopify import shopify_service
from ..services.qdrant import qdrant_service
from ..services.supabase import supabase_service
from ..services.llm import llm_service

logger = logging.getLogger("hopify.tools")


# ---------------------------------------------------------------------------
# TOOL FUNCTIONS
# ---------------------------------------------------------------------------

async def get_order_details(order_id: str) -> Dict:
    """
    Fetch full order details from Shopify.
    Strips the leading '#' if the customer typed it (e.g. '#4521' → '4521').
    """
    order_id = order_id.lstrip("#").strip()

    try:
        order = await shopify_service.get_order(order_id)
    except Exception as e:
        logger.error(f"shopify_service.get_order failed for {order_id}: {e}", exc_info=True)
        return {"error": "Failed to retrieve order. Please try again later."}

    if not order:
        return {"error": f"No order found with ID {order_id}."}

    return order


async def get_customer_orders(customer_id: str, limit: int = 5) -> Dict:
    """
    Fetch the most recent orders for a customer.
    Clamps limit to 1–10 to prevent abuse.
    """
    limit = max(1, min(limit, 10))

    try:
        orders = await shopify_service.get_customer_orders(customer_id, limit)
    except Exception as e:
        logger.error(f"shopify_service.get_customer_orders failed for {customer_id}: {e}", exc_info=True)
        return {"error": "Failed to retrieve customer orders. Please try again later."}

    return {"orders": orders or [], "count": len(orders or [])}


async def search_knowledge_base(query: str) -> Dict:
    """
    Search the store FAQ and product knowledge base using vector similarity.
    """
    if not query or not query.strip():
        return {"error": "Search query cannot be empty."}

    try:
        query_vector = await llm_service.get_embedding(query)
    except Exception as e:
        logger.error(f"Embedding generation failed for query '{query}': {e}", exc_info=True)
        return {"error": "Could not process your search query. Please try again."}

    try:
        hits = await qdrant_service.search(query_vector=query_vector, limit=5)
    except Exception as e:
        logger.error(f"Qdrant search failed for query '{query}': {e}", exc_info=True)
        return {"error": "Knowledge base search failed. Please try again."}

    # ── DEBUG ────────────────────────────────────────────────────────────
    logger.info(f"🔍 query='{query}' | hits={len(hits)} | scores={[h['score'] if isinstance(h, dict) else h.score for h in hits]}")
    if hits:
        logger.info(f"🔍 top result: {hits[0]}")
    else:
        logger.warning(f"🔍 NO HITS for query='{query}'")
    # ─────────────────────────────────────────────────────────────────────

    if not hits:
        return {"results": [], "message": "No relevant information found for that query."}

    results = []
    for hit in hits:
        # ✅ FIX: Qdrant client may return plain dicts instead of ScoredPoint objects
        if isinstance(hit, dict):
            payload = hit.get("payload") or {}
            score   = hit.get("score", 0)
        else:
            payload = hit.payload or {}
            score   = hit.score

        results.append({
            "content": payload.get("content", ""),
            "source":  payload.get("source", ""),
            "score":   round(score, 4),
        })

    return {"results": results}


async def create_refund(
    order_id: str,
    reason: str,
    note: Optional[str] = None,
) -> Dict:
    """
    Process a refund for an order after validating eligibility.
    """
    order_id = order_id.lstrip("#").strip()

    VALID_REASONS = {
        "damaged_item",
        "wrong_item",
        "not_received",
        "changed_mind",
        "quality_issue",
        "other",
    }

    if reason not in VALID_REASONS:
        return {
            "error": f"Invalid reason '{reason}'. Must be one of: {', '.join(sorted(VALID_REASONS))}."
        }

    try:
        order = await shopify_service.get_order(order_id)
    except Exception as e:
        logger.error(f"Order fetch failed before refund for {order_id}: {e}", exc_info=True)
        return {"error": "Could not retrieve order details. Please try again."}

    if not order:
        return {"error": f"No order found with ID {order_id}."}

    if order.get("status") != "delivered":
        return {
            "eligible": False,
            "reason": f"Order is currently '{order.get('status')}'. Refunds are only available for delivered orders.",
        }

    if order.get("already_refunded"):
        return {
            "eligible": False,
            "reason": "This order has already been refunded.",
        }

    delivered_at_raw = order.get("delivered_at")
    if delivered_at_raw:
        try:
            delivered_at = datetime.fromisoformat(delivered_at_raw.replace("Z", "+00:00"))
            days_since = (datetime.now(timezone.utc) - delivered_at).days
            if days_since > 30:
                return {
                    "eligible": False,
                    "reason": f"Order was delivered {days_since} days ago. Refunds are only accepted within 30 days of delivery.",
                }
        except ValueError:
            logger.warning(f"Could not parse delivered_at '{delivered_at_raw}' for order {order_id}")

    try:
        result = await shopify_service.create_refund(order_id, reason, note)
    except Exception as e:
        logger.error(f"shopify_service.create_refund failed for {order_id}: {e}", exc_info=True)
        return {"error": "Refund processing failed. Please try again or contact support."}

    try:
        await supabase_service.log_order_event(
            event_type="refund_created",
            data={
                "order_id":  order_id,
                "reason":    reason,
                "note":      note,
                "refund_id": result.get("refund_id"),
                "amount":    result.get("amount"),
            },
        )
    except Exception as e:
        logger.warning(f"Audit log failed for refund on order {order_id}: {e}")

    logger.info(f"✅ Refund created | order={order_id} | reason={reason} | id={result.get('refund_id')}")
    return result


# ---------------------------------------------------------------------------
# TOOL DEFINITIONS
# ---------------------------------------------------------------------------
AVAILABLE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_order_details",
            "description": (
                "Fetch live details for a specific order from the Shopify store. "
                "Use this whenever a customer asks about their order status, "
                "tracking information, or delivery date. "
                "Always call this before attempting a refund."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "The Shopify order ID. May include a leading '#' — that is handled automatically.",
                    }
                },
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_customer_orders",
            "description": (
                "Fetch the most recent orders for a customer by their customer ID. "
                "Use this when a customer asks about their order history or "
                "does not know their order ID."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_id": {
                        "type": "string",
                        "description": "The Shopify customer ID.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Number of recent orders to return. Defaults to 5. Max 10.",
                        "default": 5,
                    },
                },
                "required": ["customer_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge_base",
            "description": (
                "Search the store's product catalog and knowledge base. "
                "ALWAYS call this when a customer asks about products, "
                "product details, pricing, availability, brands, or categories. "
                "Also use for store policies, return windows, and shipping times."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "A natural language question or topic to search for.",
                    }
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_refund",
            "description": (
                "Process a refund for a delivered order. "
                "Only call this after confirming the order is eligible "
                "(delivered, within 30 days, not already refunded) via get_order_details. "
                "Never call this speculatively."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "The Shopify order ID to refund.",
                    },
                    "reason": {
                        "type": "string",
                        "description": (
                            "Refund reason. Must be one of: damaged_item, wrong_item, "
                            "not_received, changed_mind, quality_issue, other."
                        ),
                        "enum": [
                            "damaged_item",
                            "wrong_item",
                            "not_received",
                            "changed_mind",
                            "quality_issue",
                            "other",
                        ],
                    },
                    "note": {
                        "type": "string",
                        "description": "Optional internal note about the refund.",
                    },
                },
                "required": ["order_id", "reason"],
            },
        },
    },
]