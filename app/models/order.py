# app/models/order.py
from pydantic import BaseModel, Field, field_validator, EmailStr
from typing import Optional, List, Literal
from datetime import datetime, timezone
from decimal import Decimal

from .common import HopifyBaseModel, BaseResponse


# ---------------------------------------------------------------------------
# MONEY
# ---------------------------------------------------------------------------

class Money(BaseModel):
    """
    Explicit money model.
    FIX: Never use float for currency — floating point arithmetic causes
    rounding errors (e.g. 19.99 + 10.01 = 30.000000000000004).
    Decimal is exact. Amount is stored as a string from Shopify's API anyway.
    """
    amount: Decimal = Field(..., ge=0, description="Monetary amount")
    currency_code: str = Field(..., min_length=3, max_length=3, description="ISO 4217 currency code e.g. USD")

    @field_validator("currency_code")
    @classmethod
    def uppercase_currency(cls, v: str) -> str:
        return v.upper()

    def __str__(self) -> str:
        return f"{self.currency_code} {self.amount:.2f}"


# ---------------------------------------------------------------------------
# ADDRESS
# ---------------------------------------------------------------------------

class Address(BaseModel):
    """
    Typed shipping/billing address.
    FIX: Was a raw Dict — no validation, no autocomplete, no docs.
    """
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    address1: Optional[str] = None
    address2: Optional[str] = None
    city: Optional[str] = None
    province: Optional[str] = None
    country: Optional[str] = None
    zip: Optional[str] = None
    phone: Optional[str] = None

    @property
    def full_name(self) -> str:
        return " ".join(filter(None, [self.first_name, self.last_name]))

    @property
    def one_line(self) -> str:
        parts = filter(None, [self.address1, self.city, self.province, self.zip, self.country])
        return ", ".join(parts)


# ---------------------------------------------------------------------------
# CUSTOMER SUMMARY
# ---------------------------------------------------------------------------

class CustomerSummary(BaseModel):
    """
    Slim customer record embedded inside an order.
    FIX: Was a raw Dict — agent couldn't reliably access customer fields.
    """
    id: str
    email: Optional[EmailStr] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    orders_count: Optional[int] = None

    @property
    def full_name(self) -> str:
        return " ".join(filter(None, [self.first_name, self.last_name]))


# ---------------------------------------------------------------------------
# FULFILLMENT & TRACKING
# ---------------------------------------------------------------------------

class TrackingInfo(BaseModel):
    """Carrier tracking details for a fulfillment."""
    number: Optional[str] = Field(None, description="Tracking number")
    url: Optional[str] = Field(None, description="Carrier tracking URL")
    company: Optional[str] = Field(None, description="Carrier name e.g. UPS, FedEx")


class Fulfillment(BaseModel):
    """A single fulfillment record attached to an order."""
    id: str
    status: str
    created_at: datetime
    tracking: Optional[TrackingInfo] = None
    shipment_status: Optional[str] = Field(
        None,
        description="Carrier-reported status e.g. in_transit, delivered, failure",
    )


# ---------------------------------------------------------------------------
# LINE ITEM
# ---------------------------------------------------------------------------

class OrderLineItem(HopifyBaseModel):
    """
    A single product line within an order.
    FIX: id was int (Shopify returns string IDs); price was float → Money.
    """
    id: str                                  # FIX: Shopify IDs are strings
    name: str = Field(..., min_length=1)
    quantity: int = Field(..., ge=1)
    price: Money                             # FIX: float → typed Money
    sku: Optional[str] = None
    variant_id: Optional[str] = None
    product_id: Optional[str] = None
    vendor: Optional[str] = None
    requires_shipping: bool = True
    fulfillment_status: Optional[str] = None

    @field_validator("quantity")
    @classmethod
    def quantity_must_be_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError("Line item quantity must be at least 1.")
        return v


# ---------------------------------------------------------------------------
# ORDER
# ---------------------------------------------------------------------------

# Shopify's financial_status values
FinancialStatus = Literal[
    "pending", "authorized", "partially_paid", "paid",
    "partially_refunded", "refunded", "voided"
]

# Shopify's fulfillment_status values
FulfillmentStatus = Literal[
    "fulfilled", "partial", "unfulfilled", "restocked"
]


class Order(HopifyBaseModel):
    """
    Full Shopify order record.

    Inherits id, created_at, updated_at from HopifyBaseModel.

    Key fixes:
    - id: int → str  (Shopify order IDs are strings / GIDs)
    - total_price: float → Money
    - shipping_address: Dict → Address
    - customer: Dict → CustomerSummary
    - Added fields the agent/tools actually need:
        status, delivered_at, already_refunded, fulfillments, cancelled_at
    """
    # FIX: Shopify returns string IDs, not ints
    id: str

    # Human-readable order name shown to customers (e.g. "#1001")
    name: str = Field(..., description="Display order name, e.g. #1001")

    email: EmailStr                          # FIX: str → validated EmailStr

    # FIX: Literal types instead of bare str — prevents invalid statuses
    financial_status: FinancialStatus
    fulfillment_status: Optional[FulfillmentStatus] = None

    # FIX: float → Money for exact decimal arithmetic
    total_price: Money
    subtotal_price: Optional[Money] = None
    total_tax: Optional[Money] = None
    total_discounts: Optional[Money] = None

    line_items: List[OrderLineItem] = Field(default_factory=list)

    # FIX: Dict → typed models
    shipping_address: Optional[Address] = None
    billing_address: Optional[Address] = None
    customer: Optional[CustomerSummary] = None

    fulfillments: List[Fulfillment] = Field(
        default_factory=list,
        description="Shipment fulfillments; use these for tracking info",
    )

    # Fields the agent's refund eligibility check needs
    delivered_at: Optional[datetime] = Field(
        None,
        description="Timestamp when the order was marked delivered. "
                    "Required for refund window calculation.",
    )
    already_refunded: bool = Field(
        False,
        description="True if a full refund has already been issued.",
    )
    cancelled_at: Optional[datetime] = Field(
        None, description="Set if the order was cancelled"
    )
    cancel_reason: Optional[str] = None

    note: Optional[str] = Field(None, description="Merchant or customer note on the order")
    tags: Optional[str] = None

    # Computed helpers used by the agent
    @property
    def is_delivered(self) -> bool:
        return self.fulfillment_status == "fulfilled" and self.delivered_at is not None

    @property
    def days_since_delivery(self) -> Optional[int]:
        if not self.delivered_at:
            return None
        delta = datetime.now(timezone.utc) - self.delivered_at.replace(tzinfo=timezone.utc)
        return delta.days

    @property
    def refund_eligible(self) -> bool:
        """Quick eligibility check. Mirrors the rules in create_refund tool."""
        return (
            self.is_delivered
            and not self.already_refunded
            and self.days_since_delivery is not None
            and self.days_since_delivery <= 30
        )

    @property
    def tracking_info(self) -> Optional[TrackingInfo]:
        """Return the first available tracking record across all fulfillments."""
        for f in self.fulfillments:
            if f.tracking and f.tracking.number:
                return f.tracking
        return None


# ---------------------------------------------------------------------------
# RESPONSE MODELS
# ---------------------------------------------------------------------------

class OrderResponse(BaseResponse):
    """
    FIX: Was a standalone BaseModel — now inherits BaseResponse so the
    frontend gets the standard {success, message, data} envelope.
    """
    data: Optional[Order] = None


class OrderListResponse(BaseResponse):
    """Response for endpoints that return multiple orders."""
    data: List[Order] = Field(default_factory=list)
    count: int = 0