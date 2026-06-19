# app/services/supabase.py
from supabase import create_client, Client
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
from ..config import settings
import asyncio


class SupabaseService:
    def __init__(self):
        self.client: Client = create_client(
            settings.SUPABASE_URL,
            settings.SUPABASE_SERVICE_KEY.get_secret_value(),
        )

    def _run(self, func):
        """
        Run a blocking supabase-py call in a thread pool so it doesn't
        block the async event loop. Use this wrapper for every client call.
        """
        return asyncio.get_event_loop().run_in_executor(None, func)

    async def save_chat_message(
        self,
        session_id: str,
        role: str,           # explicit fields rather than a freeform dict
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Persist a single chat message to history."""
        row = {
            "session_id": session_id,
            "role": role,
            "content": content,
            "metadata": metadata or {},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        response = await self._run(
            lambda: self.client.table("chat_messages").insert(row).execute()
        )
        return response.data[0] if response.data else {}

    async def get_chat_history(
        self, session_id: str, limit: int = 20
    ) -> List[Dict[str, Any]]:
        """
        Return the most recent `limit` messages in chronological order
        (oldest → newest) so the LLM receives correct conversation context.
        """
        # Fetch newest N rows first, then reverse so they're oldest → newest
        response = await self._run(
            lambda: (
                self.client.table("chat_messages")
                .select("role, content, created_at, metadata")  # no wildcard — explicit columns
                .eq("session_id", session_id)
                .order("created_at", desc=True)   # newest first to apply the limit
                .limit(limit)
                .execute()
            )
        )
        messages = response.data or []
        return list(reversed(messages))  # flip to chronological for the LLM

    async def log_order_event(
        self,
        event_type: str,
        data: Dict[str, Any],
        order_id: Optional[str] = None,       # added: useful for querying later
        customer_id: Optional[str] = None,    # added: useful for querying later
    ) -> Dict[str, Any]:
        """Log a Shopify webhook event."""
        row = {
            "event_type": event_type,
            "data": data,
            "order_id": order_id,
            "customer_id": customer_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        response = await self._run(
            lambda: self.client.table("events").insert(row).execute()
        )
        return response.data[0] if response.data else {}

    async def get_session_metadata(self, session_id: str) -> Optional[Dict[str, Any]]:
        """
        Fetch session-level info (customer_id, order_id, etc.)
        useful for loading context at the start of a conversation.
        """
        response = await self._run(
            lambda: (
                self.client.table("chat_sessions")
                .select("*")
                .eq("session_id", session_id)
                .maybe_single()
                .execute()
            )
        )
        return response.data


# Global instance
supabase_service = SupabaseService()