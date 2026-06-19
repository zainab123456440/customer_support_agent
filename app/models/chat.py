# app/models/chat.py
from pydantic import BaseModel, Field, field_validator, EmailStr
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, timezone
import uuid


class ChatRequest(BaseModel):
    """Incoming request to the chat endpoint."""

    message: str = Field(..., min_length=1, max_length=2000, description="Customer message text")
    session_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="Unique session identifier — auto-generated if not provided",
    )
    customer_id: Optional[str] = Field(None, description="Shopify customer ID if authenticated")
    order_id: Optional[str] = Field(None, description="Order ID if customer is asking about a specific order")
    email: Optional[EmailStr] = Field(None, description="Customer email for identity verification")
    stream: bool = Field(False, description="Whether to stream the response")

    @field_validator("message")
    @classmethod
    def message_must_not_be_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Message cannot be blank or whitespace only.")
        return v.strip()

    @field_validator("order_id")
    @classmethod
    def normalize_order_id(cls, v: Optional[str]) -> Optional[str]:
        """Strip leading '#' so '#4521' and '4521' are treated identically."""
        if v is not None:
            return v.lstrip("#").strip() or None
        return v

    @field_validator("session_id")
    @classmethod
    def validate_session_id(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("session_id cannot be blank.")
        return v.strip()

    class Config:
        json_schema_extra = {
            "example": {
                "message": "What snowboards do you sell?",
                "session_id": "sess_abc123",        # optional — auto-generated if omitted
                "customer_id": "cust_789",          # optional
                "order_id": "4521",                 # optional
                "email": "customer@example.com",    # optional
                "stream": False,
            }
        }


class ChatMessage(BaseModel):
    """
    Persisted chat message record (stored in Supabase / used in conversation history).
    """

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    role: Literal["user", "assistant", "system"] = Field(
        ..., description="Message author role"
    )
    content: str = Field(..., min_length=1)
    session_id: str
    customer_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = Field(
        None,
        description="Optional bag for tool calls used, sources referenced, latency, etc.",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of when the message was created",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "id": "550e8400-e29b-41d4-a716-446655440000",
                "role": "assistant",
                "content": "Your order #4521 has shipped via UPS.",
                "session_id": "sess_abc123",
                "customer_id": "cust_789",
                "metadata": {"tools_used": ["get_order_details"], "latency_ms": 340},
                "created_at": "2024-01-15T10:30:00+00:00",
            }
        }


class SourceReference(BaseModel):
    """A single knowledge-base result surfaced to the customer."""

    content: str = Field(..., description="Excerpt or answer text from the knowledge base")
    source: str = Field(..., description="Document title or URL")
    score: float = Field(..., ge=0.0, le=1.0, description="Relevance score (0–1)")


class ChatResponse(BaseModel):
    """Response returned by the chat endpoint."""

    response: str = Field(..., description="Agent's reply to the customer")
    session_id: str
    customer_id: Optional[str] = None
    sources: Optional[List[SourceReference]] = Field(
        None, description="Knowledge-base excerpts used to form the response"
    )
    confidence: Optional[float] = Field(
        None, ge=0.0, le=1.0, description="Model confidence score (0–1)"
    )
    suggested_actions: Optional[List[str]] = Field(
        None, description="Quick-reply suggestions to show in the chat UI"
    )
    tools_used: Optional[List[str]] = Field(
        None, description="Names of tools called during this turn"
    )
    escalated: bool = Field(
        False, description="True if the agent triggered a human handoff"
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    class Config:
        json_schema_extra = {
            "example": {
                "response": "Your order #4521 has shipped via UPS (tracking: 1Z999AA1). Estimated delivery: Jan 18.",
                "session_id": "sess_abc123",
                "customer_id": "cust_789",
                "sources": None,
                "confidence": 0.97,
                "suggested_actions": ["Track my package", "I have another question"],
                "tools_used": ["get_order_details"],
                "escalated": False,
                "created_at": "2024-01-15T10:30:01+00:00",
            }
        }


class StreamChunk(BaseModel):
    """Single chunk yielded during a streaming response (Server-Sent Events)."""

    type: Literal["content", "tool_start", "tool_end", "done", "error"] = "content"
    content: Optional[str] = None
    session_id: str
    tools_used: Optional[List[str]] = None
    escalated: Optional[bool] = None
    error: Optional[str] = None

    class Config:
        json_schema_extra = {
            "example": {
                "type": "content",
                "content": "Your order has",
                "session_id": "sess_abc123",
            }
        }