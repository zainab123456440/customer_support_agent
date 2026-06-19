# app/services/shopify_auth.py
from ..config import settings

class ShopifyTokenManager:
    async def get_token(self) -> str:
        return settings.SHOPIFY_ACCESS_TOKEN.get_secret_value()

token_manager = ShopifyTokenManager()