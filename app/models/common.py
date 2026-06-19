# app/models/common.py
from pydantic import BaseModel, Field
from datetime import datetime, timezone
from typing import Optional, Any, List
import uuid


# ---------------------------------------------------------------------------
# BASE MODELS
# ---------------------------------------------------------------------------

class TimestampedModel(BaseModel):
    """
    Base model for any record that has created_at / updated_at timestamps.

    FIX: Both fields now default to timezone-aware UTC instead of None.
    Storing naive datetimes causes bugs when comparing across timezones and
    is deprecated in Python 3.12+.
    """
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when the record was created",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when the record was last updated",
    )

    def touch(self) -> None:
        """Update updated_at to now. Call before saving a mutated record."""
        self.updated_at = datetime.now(timezone.utc)

    class Config:
        # Allow updated_at to be mutated after construction
        frozen = False


class HopifyBaseModel(TimestampedModel):
    """
    Root base for all Hopify domain models.
    Adds a UUID primary key so every model has a stable identifier
    ready for Supabase inserts without extra boilerplate in each model.
    """
    id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="Unique record identifier (UUID v4)",
    )


# ---------------------------------------------------------------------------
# RESPONSE ENVELOPE
# ---------------------------------------------------------------------------

class BaseResponse(BaseModel):
    """
    Standard success response envelope.

    All API endpoints should return this (or a subclass) so the frontend
    always has a predictable shape to unwrap.

    FIX: Added `data` field — a response with only success/message is
    useless for endpoints that need to return a payload.
    """
    success: bool = True
    message: Optional[str] = None
    data: Optional[Any] = Field(
        None,
        description="Response payload. Shape depends on the endpoint.",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "success": True,
                "message": "Operation completed successfully.",
                "data": None,
            }
        }


class ErrorDetail(BaseModel):
    """A single structured error, used inside ErrorResponse."""
    field: Optional[str] = Field(
        None,
        description="The request field that caused the error, if applicable.",
    )
    message: str = Field(..., description="Human-readable error description.")
    code: Optional[str] = Field(
        None,
        description="Machine-readable error code (e.g. 'order_not_found').",
    )


class ErrorResponse(BaseModel):
    """
    Standard error response envelope.

    FIX: The original had no error model at all — every error was either
    a raw FastAPI 422 or an untyped dict. This gives the frontend a single
    shape to handle for all failures.
    """
    success: bool = False
    message: str = Field(..., description="Top-level summary of what went wrong.")
    errors: Optional[List[ErrorDetail]] = Field(
        None,
        description="Granular list of errors (e.g. field validation failures).",
    )
    error_code: Optional[str] = Field(
        None,
        description="Top-level machine-readable code for client-side routing.",
    )
    request_id: Optional[str] = Field(
        None,
        description="Correlation ID for tracing this request in logs.",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "success": False,
                "message": "Order not found.",
                "errors": [
                    {
                        "field": "order_id",
                        "message": "No order exists with ID 9999.",
                        "code": "order_not_found",
                    }
                ],
                "error_code": "order_not_found",
                "request_id": "req_abc123",
            }
        }


# ---------------------------------------------------------------------------
# PAGINATION
# ---------------------------------------------------------------------------

class PaginationMeta(BaseModel):
    """
    Metadata for paginated list responses.
    Attach this to any endpoint that returns a list.
    """
    total: int = Field(..., ge=0, description="Total number of records matching the query")
    page: int = Field(..., ge=1, description="Current page number (1-indexed)")
    page_size: int = Field(..., ge=1, le=100, description="Number of records per page")
    has_next: bool = Field(..., description="Whether there is a next page")
    has_prev: bool = Field(..., description="Whether there is a previous page")

    @classmethod
    def build(cls, total: int, page: int, page_size: int) -> "PaginationMeta":
        return cls(
            total=total,
            page=page,
            page_size=page_size,
            has_next=(page * page_size) < total,
            has_prev=page > 1,
        )