import uuid
import httpx
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from enum import Enum
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy import String, Float, DateTime, Enum as SAEnum, JSON, func
from sqlalchemy.dialects.postgresql import UUID
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from starlette.responses import Response

from shared.messaging import MessageBroker
from shared.middleware import MetricsMiddleware, LoggingMiddleware
import os

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL")
RABBITMQ_URL = os.getenv("RABBITMQ_URL")
CART_SERVICE_URL = os.getenv("CART_SERVICE_URL", "http://cart-service:8000")
PRODUCT_SERVICE_URL = os.getenv("PRODUCT_SERVICE_URL", "http://product-service:8000")

engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False)
broker = MessageBroker(RABBITMQ_URL)


# ── Models ────────────────────────────────────────────────────────

class Base(DeclarativeBase):
    pass


class OrderStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    status: Mapped[OrderStatus] = mapped_column(
        SAEnum(OrderStatus), default=OrderStatus.PENDING
    )
    items: Mapped[dict] = mapped_column(JSON)
    total_amount: Mapped[float] = mapped_column(Float)
    shipping_address: Mapped[dict] = mapped_column(JSON)
    payment_intent_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    tracking_number: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


# ── Schemas ───────────────────────────────────────────────────────

class AddressSchema(BaseModel):
    street: str
    city: str
    state: str
    zip_code: str
    country: str


class OrderCreate(BaseModel):
    user_id: str
    shipping_address: AddressSchema
    notes: Optional[str] = None


class OrderStatusUpdate(BaseModel):
    status: OrderStatus
    tracking_number: Optional[str] = None


# ── DB Dependency ─────────────────────────────────────────────────

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session


# ── App ───────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await broker.connect()
    logger.info("Order service started")
    yield
    await broker.close()


app = FastAPI(title="Order Service", version="1.0.0", lifespan=lifespan)
app.add_middleware(MetricsMiddleware, service_name="order-service")
app.add_middleware(LoggingMiddleware)


# ── Routes ────────────────────────────────────────────────────────

@app.post("/api/orders", status_code=201)
async def create_order(payload: OrderCreate, db: AsyncSession = Depends(get_db)):
    # 1. Fetch cart
    async with httpx.AsyncClient() as client:
        cart_resp = await client.get(
            f"{CART_SERVICE_URL}/api/cart/{payload.user_id}", timeout=10.0
        )
    if cart_resp.status_code != 200:
        raise HTTPException(status_code=400, detail="Failed to fetch cart")

    cart = cart_resp.json()
    if not cart.get("enriched_items"):
        raise HTTPException(status_code=400, detail="Cart is empty")

    # 2. Reserve inventory for each item
    async with httpx.AsyncClient() as client:
        for item in cart["enriched_items"]:
            reserve_resp = await client.post(
                f"{PRODUCT_SERVICE_URL}/api/products/{item['product_id']}/reserve",
                params={"quantity": item["quantity"]},
                timeout=10.0
            )
            if reserve_resp.status_code != 200:
                raise HTTPException(
                    status_code=400,
                    detail=f"Inventory unavailable for product {item['product_id']}"
                )

    # 3. Create order
    order = Order(
        user_id=payload.user_id,
        items=cart["enriched_items"],
        total_amount=cart["total"],
        shipping_address=payload.shipping_address.model_dump(),
        notes=payload.notes,
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)

    # 4. Clear cart
    async with httpx.AsyncClient() as client:
        await client.delete(f"{CART_SERVICE_URL}/api/cart/{payload.user_id}", timeout=5.0)

    # 5. Publish event
    await broker.publish("order.created", {
        "order_id": str(order.id),
        "user_id": payload.user_id,
        "total_amount": order.total_amount,
        "items": order.items,
        "shipping_address": order.shipping_address,
    })

    return _serialize_order(order)


@app.get("/api/orders/{order_id}")
async def get_order(order_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return _serialize_order(order)


@app.get("/api/orders/user/{user_id}")
async def get_user_orders(user_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Order).where(Order.user_id == user_id).order_by(Order.created_at.desc())
    )
    orders = result.scalars().all()
    return [_serialize_order(o) for o in orders]


@app.put("/api/orders/{order_id}/status")
async def update_order_status(
    order_id: uuid.UUID, payload: OrderStatusUpdate, db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    order.status = payload.status
    if payload.tracking_number:
        order.tracking_number = payload.tracking_number
    await db.commit()
    await db.refresh(order)

    # Publish status change event
    await broker.publish(f"order.{payload.status.value}", {
        "order_id": str(order.id),
        "user_id": order.user_id,
        "status": payload.status.value,
        "tracking_number": payload.tracking_number,
    })

    return _serialize_order(order)


def _serialize_order(order: Order) -> dict:
    return {
        "id": str(order.id),
        "user_id": order.user_id,
        "status": order.status.value,
        "items": order.items,
        "total_amount": order.total_amount,
        "shipping_address": order.shipping_address,
        "payment_intent_id": order.payment_intent_id,
        "tracking_number": order.tracking_number,
        "notes": order.notes,
        "created_at": order.created_at.isoformat(),
    }


@app.get("/health")
async def health():
    return {"status": "ok", "service": "order-service"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)