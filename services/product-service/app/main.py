import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Query
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field
from typing import Optional, List
from bson import ObjectId
from datetime import datetime
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from starlette.responses import Response
from shared.middleware import MetricsMiddleware, LoggingMiddleware
import os

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017/productdb")

db_client: AsyncIOMotorClient = None
db = None


# ── Pydantic Models ───────────────────────────────────────────────

class PyObjectId(str):
    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def validate(cls, v):
        if not ObjectId.is_valid(v):
            raise ValueError("Invalid ObjectId")
        return str(v)


class ProductCreate(BaseModel):
    name: str
    description: Optional[str] = None
    price: float = Field(gt=0)
    category: str
    inventory: int = Field(ge=0, default=0)
    images: List[str] = []
    tags: List[str] = []
    sku: Optional[str] = None


class ProductUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    price: Optional[float] = Field(None, gt=0)
    category: Optional[str] = None
    inventory: Optional[int] = Field(None, ge=0)
    images: Optional[List[str]] = None
    tags: Optional[List[str]] = None


class ProductResponse(BaseModel):
    id: str
    name: str
    description: Optional[str]
    price: float
    category: str
    inventory: int
    images: List[str]
    tags: List[str]
    sku: Optional[str]
    is_active: bool
    created_at: datetime


def serialize_product(doc) -> dict:
    doc["id"] = str(doc["_id"])
    del doc["_id"]
    return doc


# ── App Setup ─────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_client, db
    db_client = AsyncIOMotorClient(MONGO_URL)
    db = db_client.get_default_database()
    # Create indexes
    await db.products.create_index([("name", "text"), ("description", "text"), ("tags", "text")])
    await db.products.create_index("category")
    await db.products.create_index("sku", unique=True, sparse=True)
    logger.info("Product service started")
    yield
    db_client.close()


app = FastAPI(title="Product Service", version="1.0.0", lifespan=lifespan)
app.add_middleware(MetricsMiddleware, service_name="product-service")
app.add_middleware(LoggingMiddleware)


# ── Routes ────────────────────────────────────────────────────────

@app.get("/api/products")
async def list_products(
    q: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    min_price: Optional[float] = Query(None, ge=0),
    max_price: Optional[float] = Query(None, ge=0),
    in_stock: Optional[bool] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
):
    filt = {"is_active": True}
    if q:
        filt["$text"] = {"$search": q}
    if category:
        filt["category"] = category
    if min_price is not None or max_price is not None:
        filt["price"] = {}
        if min_price is not None:
            filt["price"]["$gte"] = min_price
        if max_price is not None:
            filt["price"]["$lte"] = max_price
    if in_stock:
        filt["inventory"] = {"$gt": 0}

    skip = (page - 1) * limit
    cursor = db.products.find(filt).skip(skip).limit(limit)
    products = [serialize_product(p) async for p in cursor]
    total = await db.products.count_documents(filt)

    return {
        "products": products,
        "total": total,
        "page": page,
        "pages": (total + limit - 1) // limit,
    }


@app.get("/api/products/{product_id}")
async def get_product(product_id: str):
    if not ObjectId.is_valid(product_id):
        raise HTTPException(status_code=400, detail="Invalid product ID")
    doc = await db.products.find_one({"_id": ObjectId(product_id), "is_active": True})
    if not doc:
        raise HTTPException(status_code=404, detail="Product not found")
    return serialize_product(doc)


@app.post("/api/products", status_code=201)
async def create_product(payload: ProductCreate):
    data = payload.model_dump()
    data.update({"is_active": True, "created_at": datetime.utcnow()})
    result = await db.products.insert_one(data)
    doc = await db.products.find_one({"_id": result.inserted_id})
    return serialize_product(doc)


@app.put("/api/products/{product_id}")
async def update_product(product_id: str, payload: ProductUpdate):
    if not ObjectId.is_valid(product_id):
        raise HTTPException(status_code=400, detail="Invalid product ID")
    update_data = {k: v for k, v in payload.model_dump().items() if v is not None}
    update_data["updated_at"] = datetime.utcnow()
    await db.products.update_one({"_id": ObjectId(product_id)}, {"$set": update_data})
    doc = await db.products.find_one({"_id": ObjectId(product_id)})
    return serialize_product(doc)


@app.delete("/api/products/{product_id}", status_code=204)
async def delete_product(product_id: str):
    if not ObjectId.is_valid(product_id):
        raise HTTPException(status_code=400, detail="Invalid product ID")
    await db.products.update_one(
        {"_id": ObjectId(product_id)}, {"$set": {"is_active": False}}
    )


# Internal: batch fetch by IDs (used by cart/order services)
@app.post("/api/products/batch")
async def batch_get_products(product_ids: List[str]):
    valid_ids = [ObjectId(pid) for pid in product_ids if ObjectId.is_valid(pid)]
    cursor = db.products.find({"_id": {"$in": valid_ids}})
    products = {str(p["_id"]): serialize_product(p) async for p in cursor}
    return products


# Internal: decrement inventory (called by order service)
@app.post("/api/products/{product_id}/reserve")
async def reserve_inventory(product_id: str, quantity: int):
    if not ObjectId.is_valid(product_id):
        raise HTTPException(status_code=400, detail="Invalid product ID")
    doc = await db.products.find_one({"_id": ObjectId(product_id)})
    if not doc or doc["inventory"] < quantity:
        raise HTTPException(status_code=400, detail="Insufficient inventory")
    await db.products.update_one(
        {"_id": ObjectId(product_id)}, {"$inc": {"inventory": -quantity}}
    )
    return {"reserved": True}


@app.get("/health")
async def health():
    return {"status": "ok", "service": "product-service"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)