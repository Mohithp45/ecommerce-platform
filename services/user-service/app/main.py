import logging
import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from starlette.responses import Response

from app.config import settings
from app.database import init_db
from app.routes.users import router as user_router
from shared.messaging import MessageBroker
from shared.middleware import MetricsMiddleware, LoggingMiddleware

logging.basicConfig(
    level=logging.INFO,
    format='{"time": "%(asctime)s", "level": "%(levelname)s", "service": "user-service", "message": "%(message)s"}'
)
logger = logging.getLogger(__name__)

broker = MessageBroker(settings.RABBITMQ_URL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    await init_db()
    await broker.connect()
    logger.info("User service started")
    yield
    # Shutdown
    await broker.close()
    logger.info("User service stopped")


app = FastAPI(
    title="User Service",
    description="Handles user registration, auth, and profiles",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(MetricsMiddleware, service_name=settings.SERVICE_NAME)
app.add_middleware(LoggingMiddleware)

app.include_router(user_router, prefix="/api/users", tags=["users"])


@app.get("/health")
async def health():
    return {"status": "ok", "service": settings.SERVICE_NAME}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)