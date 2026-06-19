# app/routers/chat.py
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, Query, Request
from fastapi.responses import StreamingResponse
from typing import Optional, AsyncGenerator
import logging
import json

from ..agent.agent import support_agent
from ..models.chat import ChatRequest, ChatResponse, StreamChunk
from ..models.common import ErrorResponse

logger = logging.getLogger("hopify.routers.chat")

router = APIRouter()


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def _sanitize_error(e: Exception) -> str:
    """
    Never expose raw exception messages to clients — they can leak
    internal paths, query details, or service names.
    """
    logger.error(f"Chat error: {e}", exc_info=True)
    return "An unexpected error occurred. Please try again."


async def _sse_event(data: dict) -> str:
    """Format a dict as a Server-Sent Events message."""
    return f"data: {json.dumps(data)}\n\n"


async def _stream_agent_response(
    message: str,
    session_id: str,
    customer_id: Optional[str],
    order_id: Optional[str],
) -> AsyncGenerator[str, None]:
    """
    Wraps agent.stream_response() and formats each chunk as an SSE event.
    Yields a final [DONE] sentinel so the client knows the stream ended.
    """
    try:
        async for chunk in support_agent.stream_response(
            message=message,
            session_id=session_id,
            customer_id=customer_id,
            order_id=order_id,
        ):
            yield await _sse_event(chunk)
    except Exception as e:
        error_chunk = StreamChunk(
            type="error",
            error=_sanitize_error(e),
            session_id=session_id,
        )
        yield await _sse_event(error_chunk.model_dump())
    finally:
        yield "data: [DONE]\n\n"


# ---------------------------------------------------------------------------
# POST /  — non-streaming chat
# ---------------------------------------------------------------------------

@router.post(
    "/",
    response_model=ChatResponse,
    summary="Send a message (non-streaming)",
    description="Sends a message to the support agent and waits for the full response.",
)
async def chat(request: ChatRequest):
    """
    Non-streaming endpoint. Returns the complete agent response in one payload.
    Use this for simple integrations. For better UX, use POST /stream (SSE)
    or WebSocket /ws.
    """
    try:
        result = await support_agent.handle_message(
            message=request.message,
            session_id=request.session_id,
            customer_id=request.customer_id,
            order_id=request.order_id,
        )
        return ChatResponse(
            response=result.get("response", ""),
            session_id=request.session_id,
            customer_id=request.customer_id,
        )
    except Exception as e:
        # FIX: was `raise HTTPException(detail=str(e))` — raw exception exposed to client
        raise HTTPException(status_code=500, detail=_sanitize_error(e))


# ---------------------------------------------------------------------------
# POST /stream  — SSE streaming chat
# ---------------------------------------------------------------------------

@router.post(
    "/stream",
    summary="Send a message (SSE streaming)",
    description=(
        "Streams the agent response token-by-token using Server-Sent Events. "
        "Recommended for chat UIs — the customer sees text appear in real time."
    ),
    response_class=StreamingResponse,
)
async def chat_stream_sse(request: ChatRequest):
    """
    SSE streaming endpoint. Returns `text/event-stream`.

    Each event is a JSON-encoded StreamChunk:
      {"type": "content",    "content": "...",  "session_id": "..."}
      {"type": "tool_start", "session_id": "..."}
      {"type": "tool_end",   "session_id": "..."}
      {"type": "done",       "session_id": "..."}
      {"type": "error",      "error": "...",    "session_id": "..."}

    Stream ends with the sentinel:  data: [DONE]
    """
    return StreamingResponse(
        _stream_agent_response(
            message=request.message,
            session_id=request.session_id,
            customer_id=request.customer_id,
            order_id=request.order_id,
        ),
        media_type="text/event-stream",
        headers={
            # Required for SSE to work through proxies / Nginx
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ---------------------------------------------------------------------------
# WebSocket /ws  — bidirectional streaming chat
# ---------------------------------------------------------------------------

async def _validate_ws_payload(data: dict, websocket: WebSocket) -> Optional[ChatRequest]:
    """
    Validate raw WebSocket JSON against ChatRequest.
    Sends a structured error back and returns None if invalid.
    FIX: original had no validation — missing session_id / bad data crashed silently.
    """
    try:
        return ChatRequest(**data)
    except Exception as e:
        await websocket.send_json({
            "type": "error",
            "error": "Invalid request payload.",
            "detail": str(e),
        })
        return None


@router.websocket("/ws")
async def chat_websocket(
    websocket: WebSocket,
    # FIX: added token param for auth — validate it before accepting the connection
    token: Optional[str] = Query(None, description="Optional bearer token for auth"),
):
    """
    WebSocket endpoint for bidirectional, multi-turn chat.

    Connect:  ws://host/api/chat/ws?token=<your_token>

    Each message the client sends must be a JSON object matching ChatRequest.
    The server streams back StreamChunk JSON objects, one per message.

    Use SSE (/stream) unless you specifically need client→server push mid-session.
    """
    # --- Optional auth check before accepting ---------------------------------
    # Uncomment and implement verify_ws_token() when you add auth:
    #
    # if not await verify_ws_token(token):
    #     await websocket.close(code=1008)  # 1008 = Policy Violation
    #     return

    await websocket.accept()
    logger.info(f"WebSocket connected")

    try:
        while True:
            # Receive and parse
            raw = await websocket.receive_json()
            request = await _validate_ws_payload(raw, websocket)
            if request is None:
                continue  # validation error already sent; wait for next message

            # Stream agent response back over the socket
            async for chunk in support_agent.stream_response(
                message=request.message,
                session_id=request.session_id,
                customer_id=request.customer_id,
                order_id=request.order_id,
            ):
                await websocket.send_json(chunk)

    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")

    except Exception as e:
        logger.error(f"WebSocket error: {e}", exc_info=True)
        try:
            # FIX: original sent raw str(e) — sanitize before sending
            await websocket.send_json({
                "type": "error",
                "error": _sanitize_error(e),
            })
        except Exception:
            pass  # socket may already be closed

    finally:
        try:
            await websocket.close()
        except Exception:
            pass  # already closed is fine