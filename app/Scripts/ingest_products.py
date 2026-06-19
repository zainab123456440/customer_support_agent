# backend/app/scripts/ingest_products.py
import asyncio
import logging
import sys
import os
import re

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct
from openai import AsyncOpenAI
import httpx

logger = logging.getLogger("ingest")

COLLECTION_NAME = "shopify_products"
VECTOR_SIZE     = 1536
EMBED_MODEL     = "text-embedding-3-small"


async def fetch_all_products(store_url: str, access_token: str) -> list[dict]:
    """Fetch every product from Shopify with pagination."""
    url      = f"https://{store_url}/admin/api/2025-04/products.json"
    headers  = {"X-Shopify-Access-Token": access_token}
    products = []

    async with httpx.AsyncClient(timeout=30) as client:
        params = {"limit": 250}
        while url:
            resp = await client.get(url, headers=headers, params=params)
            resp.raise_for_status()
            batch = resp.json().get("products", [])
            products.extend(batch)
            logger.info(f"  fetched {len(products)} products so far...")

            url    = None
            params = {}
            for part in resp.headers.get("Link", "").split(","):
                if 'rel="next"' in part:
                    url = part.split(";")[0].strip().strip("<>")
                    break

    return products


def build_document(product: dict) -> str:
    """Convert a Shopify product into a searchable text blob."""
    title        = product.get("title", "")
    vendor       = product.get("vendor", "")
    product_type = product.get("product_type", "")
    tags         = product.get("tags", "")
    body_html    = product.get("body_html", "") or ""

    description = re.sub(r"<[^>]+>", " ", body_html)
    description = re.sub(r"\s+", " ", description).strip()

    variants = product.get("variants", [])
    prices   = sorted({v["price"] for v in variants if v.get("price")})
    options  = []
    for v in variants:
        parts = [v.get("option1"), v.get("option2"), v.get("option3")]
        label = " / ".join(p for p in parts if p)
        if label:
            options.append(label)

    if not prices:
        price_str = "Price not available"
    elif len(prices) == 1:
        price_str = f"${prices[0]}"
    else:
        price_str = f"${prices[0]} – ${prices[-1]}"

    options_str = ", ".join(dict.fromkeys(options)) or "N/A"

    return (
        f"Product: {title}\n"
        f"Brand: {vendor}\n"
        f"Type: {product_type}\n"
        f"Price: {price_str}\n"
        f"Variants: {options_str}\n"
        f"Tags: {tags}\n"
        f"Description: {description}"
    ).strip()


async def embed_texts(texts: list[str], client: AsyncOpenAI) -> list[list[float]]:
    """Embed texts in batches of 100."""
    BATCH   = 100
    vectors = []

    for i in range(0, len(texts), BATCH):
        batch    = texts[i : i + BATCH]
        response = await client.embeddings.create(model=EMBED_MODEL, input=batch)
        vectors.extend([r.embedding for r in response.data])
        logger.info(f"  embedded {min(i + BATCH, len(texts))} / {len(texts)}")

    return vectors


async def ensure_collection(qdrant: AsyncQdrantClient):
    """Create the Qdrant collection if it doesn't already exist."""
    existing = await qdrant.get_collections()
    names    = [c.name for c in existing.collections]

    if COLLECTION_NAME in names:
        logger.info(f"Collection '{COLLECTION_NAME}' already exists.")
        return

    await qdrant.create_collection(
        collection_name=COLLECTION_NAME,
        vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
    )
    logger.info(f"Collection '{COLLECTION_NAME}' created.")


async def run_ingestion(force: bool = False):
    """
    Called from main.py on startup.
    - force=False → skips if collection already has data
    - force=True  → re-ingests everything
    """
    # Import here so settings are fully loaded before we read them
    from app.config import settings

    openai_client = AsyncOpenAI(
        api_key=settings.OPENAI_API_KEY.get_secret_value()
    )
    qdrant_client = AsyncQdrantClient(
        url=settings.QDRANT_URL,
        api_key=(
            settings.QDRANT_API_KEY.get_secret_value()
            if settings.QDRANT_API_KEY else None
        ),
    )

    try:
        # 1. Ensure collection exists
        await ensure_collection(qdrant_client)

        # 2. Check if already populated
        info  = await qdrant_client.get_collection(COLLECTION_NAME)
        count = info.points_count or 0

        if count > 0 and not force:
            logger.info(f"Collection already has {count} points — skipping ingestion.")
            return

        if force and count > 0:
            logger.info(f"Force=True — re-ingesting over existing {count} points.")

        # 3. Fetch products from Shopify
        logger.info("Fetching products from Shopify...")
        products = await fetch_all_products(
            store_url=settings.SHOPIFY_STORE_URL,
            access_token=settings.SHOPIFY_ACCESS_TOKEN.get_secret_value(),
        )
        logger.info(f"Total products fetched: {len(products)}")

        if not products:
            logger.warning("No products found. Check SHOPIFY_ACCESS_TOKEN has read_products scope.")
            return

        # 4. Build documents
        logger.info("Building documents...")
        docs = [build_document(p) for p in products]

        # 5. Generate embeddings
        logger.info("Generating embeddings...")
        vectors = await embed_texts(docs, openai_client)

        # 6. Upsert into Qdrant
        logger.info("Upserting into Qdrant...")
        points = [
            PointStruct(
                id      = idx,
                vector  = vectors[idx],
                payload = {
                    "content":    docs[idx],
                    "source":     products[idx].get("title", ""),
                    "product_id": str(products[idx].get("id", "")),
                    "handle":     products[idx].get("handle", ""),
                    "vendor":     products[idx].get("vendor", ""),
                    "price":      (
                        products[idx]["variants"][0]["price"]
                        if products[idx].get("variants") else ""
                    ),
                    "tags":       products[idx].get("tags", ""),
                    "type":       products[idx].get("product_type", ""),
                },
            )
            for idx in range(len(products))
        ]

        BATCH = 100
        for i in range(0, len(points), BATCH):
            await qdrant_client.upsert(
                collection_name=COLLECTION_NAME,
                points=points[i : i + BATCH],
            )
            logger.info(f"  upserted {min(i + BATCH, len(points))} / {len(points)}")

        logger.info(f"✅ Ingestion complete — {len(points)} products in '{COLLECTION_NAME}'.")

    finally:
        await qdrant_client.close()


if __name__ == "__main__":
    # Manual run: python -m app.scripts.ingest_products
    from dotenv import load_dotenv
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s"
    )
    asyncio.run(run_ingestion(force=True))