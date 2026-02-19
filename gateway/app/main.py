import logging
import httpx
from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import JWTError, jwt
from starlette.background import BackgroundTask
import os

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

JWT_SECRET = os.getenv("JWT_SECRET")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")

SERVICES = {
    "user":    os.getenv("USER_SERVICE_URL", "http://user-service:8000"),
    "product": os.getenv("PRODUCT_SERVICE_URL", "http://product-service:8000"),
    "cart":    os.getenv("CART_SERVICE_URL", "http://cart-service:8000"),
    "order":   os.getenv("ORDER_SERVICE_URL", "http://order-service:8000"),
    "payment": os.getenv("PAYMENT_SERVICE_URL", "http://payment-service:8000"),
}

# Public routes — no auth required
PUBLIC_ROUTES = [
    ("POST", "/api/users/register"),
    ("POST", "/api/users/login"),
    ("GET",  "/api/products"),       # prefix match
    ("GET",  "/health"),
]

app = FastAPI(title="API Gateway", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Restrict in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

security = HTTPBearer(auto_error=False)


def is_public(method: str, path: str) -> bool:
    for pub_method, pub_path in PUBLIC_ROUTES:
        if method == pub_method and path.startswith(pub_path):
            return True
    return False


def verify_jwt(token: str) -> dict:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")


def resolve_service(path: str) -> tuple[str, str]:
    """Map request path to the target service URL."""
    routing = {
        "/api/users":    "user",
        "/api/products": "product",
        "/api/cart":     "cart",
        "/api/orders":   "order",
        "/api/payments": "payment",
    }
    for prefix, service_name in routing.items():
        if path.startswith(prefix):
            base_url = SERVICES[service_name]
            return base_url, path
    raise HTTPException(status_code=404, detail="Service not found")

@app.get("/health")
async def health():
    """Aggregate health from all services."""
    statuses = {}
    async with httpx.AsyncClient(timeout=5.0) as client:
        for name, url in SERVICES.items():
            try:
                r = await client.get(f"{url}/health")
                statuses[name] = "ok" if r.status_code == 200 else "degraded"
            except Exception:
                statuses[name] = "unreachable"

    overall = "ok" if all(s == "ok" for s in statuses.values()) else "degraded"
    return {"status": overall, "services": statuses}


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
)
async def gateway_proxy(
    path: str,
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    full_path = f"/{path}"

    # ── Auth check ─────────────────────────────────────────────────
    user_payload = None
    if not is_public(request.method, full_path):
        if not credentials:
            raise HTTPException(status_code=401, detail="Authorization required")
        user_payload = verify_jwt(credentials.credentials)

    # ── Route resolution ───────────────────────────────────────────
    target_base, target_path = resolve_service(full_path)
    target_url = f"{target_base}{target_path}"
    if request.url.query:
        target_url += f"?{request.url.query}"

    # ── Forward request ────────────────────────────────────────────
    headers = dict(request.headers)
    headers.pop("host", None)

    # Inject user context for downstream services
    if user_payload:
        headers["X-User-Id"] = user_payload.get("sub", "")
        headers["X-User-Email"] = user_payload.get("email", "")

    body = await request.body()

    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            response = await client.request(
                method=request.method,
                url=target_url,
                headers=headers,
                content=body,
            )
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Service unavailable")
        except httpx.TimeoutException:
            raise HTTPException(status_code=504, detail="Service timeout")

    return JSONResponse(
        content=response.json() if response.content else None,
        status_code=response.status_code,
        headers=dict(response.headers),
    )


# @app.get("/health")
# async def health():
#     """Aggregate health from all services."""
#     statuses = {}
#     async with httpx.AsyncClient(timeout=5.0) as client:
#         for name, url in SERVICES.items():
#             try:
#                 r = await client.get(f"{url}/health")
#                 statuses[name] = "ok" if r.status_code == 200 else "degraded"
#             except Exception:
#                 statuses[name] = "unreachable"

#     overall = "ok" if all(s == "ok" for s in statuses.values()) else "degraded"
#     return {"status": overall, "services": statuses}