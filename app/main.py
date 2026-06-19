# app/main.py
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
from fastapi.staticfiles import StaticFiles

import logging
import sys

from .config import settings

# ====================== LOGGING ======================
logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(settings.APP_NAME)


# ====================== LIFESPAN ======================
@asynccontextmanager
async def lifespan(app: FastAPI):
    # ---- STARTUP ----
    logger.info(f"Starting {settings.APP_NAME} v1.0.0")
    logger.info(f"Environment : {settings.ENVIRONMENT}")
    logger.info(f"Shopify store: {settings.SHOPIFY_STORE_URL}")
    logger.info(f"LLM          : {settings.LLM_PROVIDER} / {settings.LLM_MODEL}")

    try:
        from .services.shopify import shopify_service
        from .services.llm import llm_service
        from .services.supabase import supabase_service
        from .services.qdrant import qdrant_service
        from .agent.agent import support_agent

        app.state.shopify  = shopify_service
        app.state.llm      = llm_service
        app.state.supabase = supabase_service
        app.state.qdrant   = qdrant_service
        app.state.agent    = support_agent

        app.state.initialized_services = [
            "shopify", "llm", "supabase", "qdrant", "agent"
        ]

        logger.info("All services initialized successfully")

        # ---- AUTO INGEST (only if collection is empty) ----
        try:
            from .Scripts.ingest_products import run_ingestion
            await run_ingestion(force=False)
        except Exception as e:
            logger.warning(f"Product ingestion skipped or failed: {e}")

    except Exception as e:
        logger.critical(f"Service initialization failed: {e}", exc_info=True)
        raise

    app.state.ready = True
    logger.info(f"{settings.APP_NAME} is ready to serve traffic")

    yield

    # ---- SHUTDOWN ----
    logger.info(f"Shutting down {settings.APP_NAME}...")
    app.state.ready = False
    try:
        await app.state.shopify.close()
        logger.info("Graceful shutdown completed")
    except Exception as e:
        logger.warning(f"Error during shutdown cleanup: {e}")


# ====================== APP FACTORY ======================
is_prod = settings.ENVIRONMENT == "production"

app = FastAPI(
    title=settings.APP_NAME,
    description="AI-Powered Customer Support Agent for Shopify Stores",
    version="1.0.0",
    lifespan=lifespan,
    debug=settings.DEBUG,
    docs_url=None if is_prod else "/docs",
    redoc_url=None if is_prod else "/redoc",
    openapi_url=None if is_prod else "/openapi.json",
)


# ====================== MIDDLEWARE ======================
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ====================== ROUTERS ======================
from .routers import chat_router, orders_router, refunds_router, webhooks_router

app.include_router(chat_router,     prefix="/api/chat",     tags=["Chat"])
app.include_router(orders_router,   prefix="/api/orders",   tags=["Orders"])
app.include_router(refunds_router,  prefix="/api/refunds",  tags=["Refunds"])
app.include_router(webhooks_router, prefix="/api/webhooks", tags=["Webhooks"])

# ====================== STATIC WIDGET ======================
app.mount("/widget", StaticFiles(directory="../widget"), name="widget")


# ====================== HEALTH CHECKS ======================
@app.get("/health", tags=["Health"])
async def health_check():
    """Liveness probe — confirms the process is alive."""
    return {
        "status": "healthy",
        "environment": settings.ENVIRONMENT,
        "app": settings.APP_NAME,
    }


@app.get("/health/ready", tags=["Health"])
async def readiness_check(request: Request):
    """Readiness probe — returns 503 until startup completes."""
    ready = getattr(request.app.state, "ready", False)

    if not ready:
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "message": "Services are still initialising, please retry shortly.",
            },
        )

    services = getattr(request.app.state, "initialized_services", [])
    return {"status": "ready", "services": services}


# ====================== ROOT ======================
@app.get("/", tags=["Root"])
async def root():
    docs = None if is_prod else "/docs"
    return {
        "app": settings.APP_NAME,
        "version": "1.0.0",
        "health": "/health",
        "chat": "/api/chat",
        **({"docs": docs} if docs else {}),
    }


# ====================== EXCEPTION HANDLERS ======================
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.warning(f"Validation error on {request.url}: {exc.errors()}")
    return JSONResponse(
        status_code=422,
        content={
            "detail": exc.errors(),
            "message": "Validation error — check your request body or query parameters.",
        },
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"Unhandled exception on {request.url}: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"message": "An unexpected error occurred. Please try again later."},
    )