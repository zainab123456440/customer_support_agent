# app/models/refund.py
from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Optional, List, Literal
from datetime import datetime, timezone
from decimal import Decimal

from .common import HopifyBaseModel, BaseResponse
from .order import Money


# ---------------------------------------------------------------------------
# ENUMS / LITERALS
# ---------------------------------------------------------------------------

# Shopify restock types
RestockType = Literal["return", "cancel", "no_restock"]

# Mirrors the validated enum in tools.py — single source of truth
RefundReason = Literal[
    "damaged_item",
    "wrong_item",
    "not_received",
    "changed_mind",
    "quality_issue",
    "other",
]

# Possible states of a refund record
RefundStatus = Literal["pending", "processing", "succeeded", "failed", "cancelled"]


# ---------------------------------------------------------------------------
# LINE-ITEM REFUND
# ---------------------------------------------------------------------------

class RefundLineItem(BaseModel):
    """
    Identifies which line items (and how many units) to refund.

    FIX: line_item_id was int — Shopify line item IDs are strings.
    FIX: restock_type was a plain str with a comment — now a Literal enum.
    """
    line_item_id: str = Field(..., description="Shopify line item ID (string, not int)")   # FIX: int → str
    quantity: int = Field(..., ge=1, description="Number of units to refund")
    restock_type: RestockType = Field(                                                      # FIX: str → Literal
        "return",
        description="How inventory should be handled: return, cancel, or no_restock",
    )

    @field_validator("quantity")
    @classmethod
    def quantity_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError("Refund quantity must be at least 1.")
        return v


# ---------------------------------------------------------------------------
# REFUND REQUEST
# ---------------------------------------------------------------------------

class RefundRequest(BaseModel):
    """
    Payload sent to POST /api/refunds.

    FIX: reason was a comment-documented str — now a validated Literal enum
         that matches tools.py exactly, so invalid reasons are rejected at
         the API boundary before reaching the agent.
    FIX: Added amount field for partial refunds.
    FIX: Added mutual-exclusion validation between full_refund and
         refund_line_items — you can't request both at once.
    """
    order_id: str = Field(..., min_length=1, description="Shopify order ID")
    reason: RefundReason = Field(                                                # FIX: bare str → Literal
        ...,
        description="Reason code for the refund",
    )
    note: Optional[str] = Field(
        None,
        max_length=500,
        description="Internal note visible to store staff only",
    )
    refund_line_items: Optional[List[RefundLineItem]] = Field(
        None,
        description="Specific line items to refund. Leave None for a full refund.",
    )
    full_refund: bool = Field(
        False,
        description="If True, refunds the entire order. Cannot be combined with refund_line_items.",
    )
    # Added: support partial refund by amount (e.g. goodwill credit)
    amount: Optional[Decimal] = Field(
        None,
        ge=Decimal("0.01"),
        description="Specific amount to refund. Use for partial/goodwill refunds.",
    )

    @field_validator("order_id")
    @classmethod
    def normalize_order_id(cls, v: str) -> str:
        """Strip leading '#' — consistent with tools.py and ChatRequest."""
        return v.lstrip("#").strip()

    @model_validator(mode="after")
    def validate_refund_scope(self) -> "RefundRequest":
        """
        Exactly one of full_refund, refund_line_items, or amount must be set.
        Prevents ambiguous requests that would cause the Shopify API to error.
        """
        scopes = [
            self.full_refund,
            bool(self.refund_line_items),
            self.amount is not None,
        ]
        if sum(scopes) == 0:
            raise ValueError(
                "Specify at least one of: full_refund=True, refund_line_items, or amount."
            )
        if sum(scopes) > 1:
            raise ValueError(
                "full_refund, refund_line_items, and amount are mutually exclusive. Set only one."
            )
        return self

    class Config:
        json_schema_extra = {
            "example": {
                "order_id": "4521",
                "reason": "damaged_item",
                "note": "Customer sent photo of broken item.",
                "full_refund": True,
            }
        }


# ---------------------------------------------------------------------------
# REFUND RECORD  (stored in Supabase + returned by Shopify)
# ---------------------------------------------------------------------------

class RefundRecord(HopifyBaseModel):
    """
    A refund that has been created and persisted.

    FIX: amount was float → Money for exact decimal arithmetic.
    FIX: status was bare str → Literal enum.
    FIX: created_at was a plain datetime with no default → inherited from
         HopifyBaseModel with timezone-aware UTC default.
    """
    refund_id: str = Field(..., description="Shopify refund ID")
    order_id: str
    status: RefundStatus = Field("pending", description="Current refund status")  # FIX: str → Literal
    amount: Money                                                                   # FIX: float → Money
    reason: RefundReason
    note: Optional[str] = None
    refund_line_items: Optional[List[RefundLineItem]] = None
    full_refund: bool = False

    # When the refund was processed by the payment gateway (may lag created_at)
    processed_at: Optional[datetime] = Field(
        None,
        description="UTC timestamp when the payment gateway confirmed the refund",
    )
    # Estimated days for funds to appear on customer's statement
    eta_days: Optional[int] = Field(
        None,
        ge=1,
        le=30,
        description="Estimated business days until funds reach the customer",
    )
    # Staff-facing audit trail
    initiated_by: Optional[str] = Field(
        None,
        description="Who triggered the refund: 'agent', 'staff', or a staff member's ID",
    )

    @property
    def is_settled(self) -> bool:
        return self.status == "succeeded"

    @property
    def is_failed(self) -> bool:
        return self.status in ("failed", "cancelled")


# ---------------------------------------------------------------------------
# RESPONSE MODELS
# ---------------------------------------------------------------------------

class RefundResponse(BaseResponse):
    """
    FIX: Was a standalone BaseModel with its own ad-hoc fields.
    Now inherits BaseResponse for the standard {success, message, data}
    envelope. All refund data lives in `data` as a RefundRecord.
    """
    data: Optional[RefundRecord] = None

    class Config:
        json_schema_extra = {
            "example": {
                "success": True,
                "message": "Refund of USD 49.99 has been issued.",
                "data": {
                    "id": "550e8400-e29b-41d4-a716-446655440000",
                    "refund_id": "ref_abc123",
                    "order_id": "4521",
                    "status": "succeeded",
                    "amount": {"amount": "49.99", "currency_code": "USD"},
                    "reason": "damaged_item",
                    "eta_days": 5,
                    "created_at": "2024-01-15T10:30:00+00:00",
                },
            }
        }


class RefundEligibilityResponse(BaseResponse):
    """
    Response for a pre-flight eligibility check endpoint.
    Lets the frontend show 'Request Refund' / 'Not Eligible' before
    the customer even submits the form.
    """
    eligible: bool = False
    reason: Optional[str] = Field(
        None,
        description="Human-readable explanation of why the order is or isn't eligible",
    )
    days_remaining: Optional[int] = Field(
        None,
        description="Days left in the return window, if eligible",
    )