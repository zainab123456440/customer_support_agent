# app/services/qdrant.py
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Filter, FieldCondition, MatchValue, ScoredPoint
from typing import Optional, Any
import logging
from ..config import settings

logger = logging.getLogger("hopify.qdrant")


class QdrantService:
    def __init__(self):
        self.client = AsyncQdrantClient(
            url=settings.QDRANT_URL,
            api_key=(
                settings.QDRANT_API_KEY.get_secret_value()
                if settings.QDRANT_API_KEY
                else None
            ),
        )
        self.collection_name = settings.QDRANT_COLLECTION_NAME

    async def search(
        self,
        query_vector: list[float],
        limit: int = 5,
        query_filter: Optional[Filter] = None,
    ) -> list[dict[str, Any]]:
        """Semantic search in FAQ / product knowledge base."""
        try:
            results = await self.client.query_points(
                collection_name=self.collection_name,
                query=query_vector,
                limit=limit,
                query_filter=query_filter,
                with_payload=True,
            )
            hits = results.points
        except Exception as e:
            logger.error(f"Search failed: {e}", exc_info=True)
            return []

        return [
            {
                "id":      str(hit.id),
                "score":   hit.score,
                "payload": hit.payload or {},
            }
            for hit in hits
        ]

    def build_filter(self, field: str, value: str) -> Filter:
        """Helper to build a simple equality filter."""
        return Filter(
            must=[FieldCondition(key=field, match=MatchValue(value=value))]
        )


qdrant_service = QdrantService()