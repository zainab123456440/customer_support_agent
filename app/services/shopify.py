# app/services/shopify.py
import httpx
from typing import Optional, Dict, Any, List
from ..config import settings
from .shopify_auth import token_manager


class ShopifyService:
    def __init__(self):
        self.store_url = settings.SHOPIFY_STORE_URL
        self.api_version = settings.SHOPIFY_API_VERSION
        self.base_url = f"https://{self.store_url}/admin/api/{self.api_version}"
        # No shared client — we need a fresh token per request
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    async def close(self):
        await self._client.aclose()

    async def _get(self, path: str, params: Optional[Dict] = None) -> Optional[Dict]:
        url = f"{self.base_url}{path}"
        # Always fetch token (cached unless expired)
        token = await token_manager.get_token()
        headers = {"X-Shopify-Access-Token": token}
        try:
            response = await self._client.get(url, params=params, headers=headers)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            print(f"[ShopifyService] HTTP error {e.response.status_code} for {url}")
            raise
        except httpx.RequestError as e:
            print(f"[ShopifyService] Request failed for {url}: {e}")
            raise

    # --- rest of methods unchanged ---
    async def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        data = await self._get(f"/orders/{order_id}.json")
        return data.get("order") if data else None

    async def get_customer_orders(self, customer_id: str, limit: int = 10) -> List[Dict[str, Any]]:
        data = await self._get(
            "/orders.json",
            params={"customer_id": customer_id, "limit": limit, "status": "any"},
        )
        return data.get("orders", []) if data else []

    async def get_refund(self, order_id: str, refund_id: str) -> Optional[Dict[str, Any]]:
        data = await self._get(f"/orders/{order_id}/refunds/{refund_id}.json")
        return data.get("refund") if data else None

    async def get_order_refunds(self, order_id: str) -> List[Dict[str, Any]]:
        data = await self._get(f"/orders/{order_id}/refunds.json")
        return data.get("refunds", []) if data else []

    async def get_customer(self, customer_id: str) -> Optional[Dict[str, Any]]:
        data = await self._get(f"/customers/{customer_id}.json")
        return data.get("customer") if data else None


shopify_service = ShopifyService()