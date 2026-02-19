import logging
import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import Mail
from twilio.rest import Client as TwilioClient
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from starlette.responses import Response

from shared.messaging import MessageBroker
from shared.middleware import MetricsMiddleware
import os

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

RABBITMQ_URL = os.getenv("RABBITMQ_URL")
SENDGRID_API_KEY = os.getenv("SENDGRID_API_KEY")
FROM_EMAIL = os.getenv("FROM_EMAIL", "noreply@store.com")
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER")

broker = MessageBroker(RABBITMQ_URL)
sg = SendGridAPIClient(SENDGRID_API_KEY)
twilio = TwilioClient(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)


# ── Email / SMS Helpers ───────────────────────────────────────────

async def send_email(to: str, subject: str, html_content: str):
    try:
        message = Mail(
            from_email=FROM_EMAIL,
            to_emails=to,
            subject=subject,
            html_content=html_content,
        )
        sg.send(message)
        logger.info(f"Email sent to {to}")
    except Exception as e:
        logger.error(f"Email error: {e}")


async def send_sms(to: str, body: str):
    try:
        twilio.messages.create(body=body, from_=TWILIO_FROM_NUMBER, to=to)
        logger.info(f"SMS sent to {to}")
    except Exception as e:
        logger.error(f"SMS error: {e}")


# ── Event Handlers ────────────────────────────────────────────────

async def handle_user_registered(data: dict):
    await send_email(
        to=data["email"],
        subject="Welcome to Our Store! 🎉",
        html_content=f"""
        <h1>Welcome, {data.get('full_name', 'Valued Customer')}!</h1>
        <p>Your account has been created successfully.</p>
        <p>Start shopping now and enjoy exclusive deals!</p>
        """
    )


async def handle_order_created(data: dict):
    # In real app, fetch user email from user service
    logger.info(f"Order created event: {data['order_id']}")
    # Demo: send notification event details to logs
    # In production: fetch user email, then send


async def handle_payment_succeeded(data: dict):
    logger.info(f"Payment succeeded for order: {data['order_id']}")
    await broker.publish("order.status.update", {
        "order_id": data["order_id"],
        "status": "confirmed",
        "payment_intent_id": data["payment_intent_id"],
    })


async def handle_order_shipped(data: dict):
    logger.info(f"Order {data['order_id']} shipped, tracking: {data.get('tracking_number')}")


# ── App ───────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    await broker.connect()

    # Subscribe to all relevant events
    await broker.subscribe("user.registered", "notif.user.registered", handle_user_registered)
    await broker.subscribe("order.created", "notif.order.created", handle_order_created)
    await broker.subscribe("payment.succeeded", "notif.payment.succeeded", handle_payment_succeeded)
    await broker.subscribe("order.shipped", "notif.order.shipped", handle_order_shipped)

    logger.info("Notification service started and listening for events")
    yield
    await broker.close()


app = FastAPI(title="Notification Service", version="1.0.0", lifespan=lifespan)
app.add_middleware(MetricsMiddleware, service_name="notification-service")


@app.get("/health")
async def health():
    return {"status": "ok", "service": "notification-service"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)