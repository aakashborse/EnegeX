"""Warranty and degradation guardrail endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel

from energex.core.models import DegradationSummary, NormalisedTelemetry, WarrantyCheck, WarrantyEnvelope
from energex.warranty.guardrails import WarrantyGuardrailEngine

router = APIRouter(prefix="/warranty", tags=["Warranty & Degradation"])

_engine = WarrantyGuardrailEngine()


class DegradationRequest(BaseModel):
    telemetry: NormalisedTelemetry
    envelope: WarrantyEnvelope
    rated_energy_mwh: float
    ytd_throughput_mwh: float = 0.0


class DegradationResponse(BaseModel):
    summary: DegradationSummary
    interval_checks: list[WarrantyCheck]


@router.post("/check", response_model=DegradationResponse)
async def check_degradation(body: DegradationRequest) -> DegradationResponse:
    """
    Evaluate normalised telemetry against a warranty envelope.

    Returns per-interval WarrantyCheck objects and a period DegradationSummary.
    When SoC or temperature data is absent, the response explicitly flags
    data insufficiency rather than producing a misleading estimate.
    """
    checks = [
        _engine.check_interval(interval, body.envelope)
        for interval in body.telemetry.intervals
    ]
    summary = _engine.check_period(
        telemetry=body.telemetry,
        envelope=body.envelope,
        rated_energy_mwh=body.rated_energy_mwh,
        ytd_throughput_mwh=body.ytd_throughput_mwh,
    )
    return DegradationResponse(summary=summary, interval_checks=checks)
