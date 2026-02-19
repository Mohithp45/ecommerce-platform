import stripe
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from typing import Optional
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from starlette.responses import Response

from shared.messaging import MessageBroker
from shared.middleware import MetricsMiddleware, LoggingMiddleware
import os

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

stripe.api_key = os.getenv("STRIPE_SECRET_KEY")
RABBITMQ_URL = os.getenv("RABBITMQ_URL")
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "")

broker = MessageBroker(RABBITMQ_URL)


# ── Schemas ───────────────────────────────────────────────────────

class PaymentIntentCreate(BaseModel):
    order_id: str
    amount: float          # In USD
    currency: str = "usd"
    user_id: str
    metadata: Optional[dict] = None


class PaymentConfirm(BaseModel):
    payment_intent_id: str
    order_id: str


# ── App ───────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    await broker.connect()
    logger.info("Payment service started")
    yield
    await broker.close()


app = FastAPI(title="Payment Service", version="1.0.0", lifespan=lifespan)
app.add_middleware(MetricsMiddleware, service_name="payment-service")
app.add_middleware(LoggingMiddleware)


# ── Routes ────────────────────────────────────────────────────────

@app.post("/api/payments/create-intent")
async def create_payment_intent(payload: PaymentIntentCreate):
    try:
        intent = stripe.PaymentIntent.create(
            amount=int(payload.amount * 100),  # Stripe uses cents
            currency=payload.currency,
            metadata={
                "order_id": payload.order_id,
                "user_id": payload.user_id,
                **(payload.metadata or {}),
            },
        )
        return {
            "client_secret": intent.client_secret,
            "payment_intent_id": intent.id,
            "amount": payload.amount,
            "currency": payload.currency,
        }
    except stripe.error.StripeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/payments/webhook")
async def stripe_webhook(request: Request):
    """Handle Stripe webhook events."""
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature")

    try:
        event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid payload")
    except stripe.error.SignatureVerificationError:
        raise HTTPException(status_code=400, detail="Invalid signature")

    if event["type"] == "payment_intent.succeeded":
        intent = event["data"]["object"]
        order_id = intent["metadata"].get("order_id")
        await broker.publish("payment.succeeded", {
            "order_id": order_id,
            "payment_intent_id": intent["id"],
            "amount": intent["amount"] / 100,
            "user_id": intent["metadata"].get("user_id"),
        })

    elif event["type"] == "payment_intent.payment_failed":
        intent = event["data"]["object"]
        order_id = intent["metadata"].get("order_id")
        await broker.publish("payment.failed", {
            "order_id": order_id,
            "payment_intent_id": intent["id"],
            "error": intent.get("last_payment_error", {}).get("message"),
        })

    return {"status": "received"}


@app.get("/api/payments/{payment_intent_id}")
async def get_payment_status(payment_intent_id: str):
    try:
        intent = stripe.PaymentIntent.retrieve(payment_intent_id)
        return {
            "id": intent.id,
            "status": intent.status,
            "amount": intent.amount / 100,
            "currency": intent.currency,
            "metadata": intent.metadata,
        }
    except stripe.error.StripeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/health")
async def health():
    return {"status": "ok", "service": "payment-service"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)