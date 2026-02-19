import json
import logging
import httpx
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from typing import Optional
from redis.asyncio import from_url as redis_from_url
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from starlette.responses import Response
import os

from shared.middleware import MetricsMiddleware, LoggingMiddleware

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
PRODUCT_SERVICE_URL = os.getenv("PRODUCT_SERVICE_URL", "http://product-service:8000")
CART_TTL = 7 * 24 * 3600  # 7 days

redis = None


# ── Schemas ───────────────────────────────────────────────────────

class CartItemAdd(BaseModel):
    product_id: str
    quantity: int = Field(ge=1, default=1)


class CartItemUpdate(BaseModel):
    quantity: int = Field(ge=0)


# ── Helpers ───────────────────────────────────────────────────────

def cart_key(user_id: str) -> str:
    return f"cart:{user_id}"


async def get_cart_raw(user_id: str) -> dict:
    data = await redis.get(cart_key(user_id))
    return json.loads(data) if data else {"items": {}, "user_id": user_id}


async def save_cart(user_id: str, cart: dict):
    await redis.setex(cart_key(user_id), CART_TTL, json.dumps(cart))


async def enrich_cart(cart: dict) -> dict:
    """Fetch product details and compute totals."""
    if not cart["items"]:
        return {**cart, "enriched_items": [], "total": 0, "item_count": 0}

    product_ids = list(cart["items"].keys())
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{PRODUCT_SERVICE_URL}/api/products/batch",
            json=product_ids,
            timeout=5.0
        )
        products = resp.json() if resp.status_code == 200 else {}

    enriched = []
    total = 0
    for pid, qty in cart["items"].items():
        product = products.get(pid, {})
        if product:
            line_total = product["price"] * qty
            total += line_total
            enriched.append({
                "product_id": pid,
                "quantity": qty,
                "name": product["name"],
                "price": product["price"],
                "line_total": line_total,
                "image": product["images"][0] if product.get("images") else None,
            })

    return {
        **cart,
        "enriched_items": enriched,
        "total": round(total, 2),
        "item_count": sum(cart["items"].values()),
    }


# ── App ───────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    global redis
    redis = redis_from_url(REDIS_URL, decode_responses=True)
    logger.info("Cart service started")
    yield
    await redis.aclose()


app = FastAPI(title="Cart Service", version="1.0.0", lifespan=lifespan)
app.add_middleware(MetricsMiddleware, service_name="cart-service")
app.add_middleware(LoggingMiddleware)


# ── Routes ────────────────────────────────────────────────────────

@app.get("/api/cart/{user_id}")
async def get_cart(user_id: str):
    cart = await get_cart_raw(user_id)
    return await enrich_cart(cart)


@app.post("/api/cart/{user_id}/items", status_code=201)
async def add_item(user_id: str, payload: CartItemAdd):
    cart = await get_cart_raw(user_id)

    # Verify product exists
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"{PRODUCT_SERVICE_URL}/api/products/{payload.product_id}", timeout=5.0
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=404, detail="Product not found")

    product = resp.json()
    current_qty = cart["items"].get(payload.product_id, 0)
    new_qty = current_qty + payload.quantity

    if product["inventory"] < new_qty:
        raise HTTPException(status_code=400, detail="Insufficient inventory")

    cart["items"][payload.product_id] = new_qty
    await save_cart(user_id, cart)
    return await enrich_cart(cart)


@app.put("/api/cart/{user_id}/items/{product_id}")
async def update_item(user_id: str, product_id: str, payload: CartItemUpdate):
    cart = await get_cart_raw(user_id)

    if payload.quantity == 0:
        cart["items"].pop(product_id, None)
    else:
        cart["items"][product_id] = payload.quantity

    await save_cart(user_id, cart)
    return await enrich_cart(cart)


@app.delete("/api/cart/{user_id}/items/{product_id}", status_code=204)
async def remove_item(user_id: str, product_id: str):
    cart = await get_cart_raw(user_id)
    cart["items"].pop(product_id, None)
    await save_cart(user_id, cart)


@app.delete("/api/cart/{user_id}", status_code=204)
async def clear_cart(user_id: str):
    await redis.delete(cart_key(user_id))


@app.get("/health")
async def health():
    return {"status": "ok", "service": "cart-service"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)