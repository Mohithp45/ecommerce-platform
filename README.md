# E-Commerce Microservices Platform

A production-grade e-commerce platform built with **Python, FastAPI, and Docker** using microservices architecture.

## Architecture
```
Client → API Gateway (:8080)
              ├── User Service     → PostgreSQL
              ├── Product Service  → MongoDB
              ├── Cart Service     → Redis
              ├── Order Service    → PostgreSQL
              └── Payment Service  → Stripe
                        ↓
                   RabbitMQ
                        ↓
              Notification Service → SendGrid + Twilio
```

## Tech Stack

| Technology | Purpose |
|---|---|
| Python + FastAPI | All microservices |
| PostgreSQL | Users and Orders |
| MongoDB | Product catalog |
| Redis | Shopping cart |
| RabbitMQ | Async messaging |
| Docker + Compose | Containerization |
| Prometheus + Grafana | Monitoring |
| ELK Stack | Centralized logging |

## Quick Start

### Prerequisites
- Docker Desktop installed and running

### Run Locally
```bash
git clone https://github.com/YOUR_USERNAME/ecommerce-platform.git
cd ecommerce-platform

# Copy shared utilities into each service
for service in user-service product-service cart-service order-service payment-service notification-service; do
  mkdir -p services/$service/shared
  cp services/shared/messaging.py services/$service/shared/
  cp services/shared/middleware.py services/$service/shared/
  touch services/$service/shared/__init__.py
done

# Copy your env file
cp .env.example .env
# Edit .env and fill in your real values

# Start everything
docker compose up --build -d

# Check all services are healthy
curl http://localhost:8080/health
```

## API Endpoints

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| POST | /api/users/register | No | Register new user |
| POST | /api/users/login | No | Login, returns JWT token |
| GET | /api/products | No | Browse all products |
| POST | /api/products | Yes | Create a product |
| GET | /api/cart/{user_id} | Yes | View cart |
| POST | /api/cart/{user_id}/items | Yes | Add item to cart |
| POST | /api/orders | Yes | Place an order |

## Dashboards

| Tool | URL | Credentials |
|---|---|---|
| API Docs | http://localhost:8080/docs | none |
| RabbitMQ | http://localhost:15672 | admin / admin123 |
| Grafana | http://localhost:3000 | admin / admin123 |
| Kibana | http://localhost:5601 | none |
| Prometheus | http://localhost:9090 | none |

## Key Concepts Demonstrated

- Microservices architecture with independent services
- JWT authentication and authorization
- Async messaging between services via RabbitMQ
- Multiple databases for different use cases (PostgreSQL, MongoDB, Redis)
- Docker containerization and orchestration
- API Gateway pattern
- Centralized monitoring with Prometheus and Grafana
- Centralized logging with ELK stack
