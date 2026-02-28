"""
EnegeX FastAPI application entry point.

Mounts all routers and provides health / metadata endpoints.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from energex.api.routes import assets, settlement, telemetry, warranty

app = FastAPI(
    title="EnegeX — BESS Revenue & Performance Assurance",
    description=(
        "Vendor-agnostic platform for continuous reconciliation of SCADA/EMS/BMS telemetry, "
        "market awards, revenue-grade metering, and settlement statements. "
        "Reduces avoidable revenue leakage and disputes while keeping batteries inside "
        "warranty and safety envelopes."
    ),
    version="0.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(assets.router, prefix="/api/v1")
app.include_router(telemetry.router, prefix="/api/v1")
app.include_router(settlement.router, prefix="/api/v1")
app.include_router(warranty.router, prefix="/api/v1")


@app.get("/health", tags=["Meta"])
async def health() -> dict[str, str]:
    return {"status": "ok", "version": "0.1.0"}


@app.get("/", tags=["Meta"])
async def root() -> dict[str, str]:
    return {
        "product": "EnegeX",
        "description": "BESS Revenue & Performance Assurance Platform",
        "docs": "/docs",
    }
