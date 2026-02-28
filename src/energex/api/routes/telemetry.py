"""Telemetry ingestion and quality analysis endpoints."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Body, HTTPException

from energex.core.models import NormalisedTelemetry, TelemetryInterval
from energex.telemetry.normalizer import TelemetryNormaliser
from energex.telemetry.quality import QualityReport

router = APIRouter(prefix="/telemetry", tags=["Telemetry"])

_normaliser = TelemetryNormaliser()


class TelemetryIngestRequest(NormalisedTelemetry.__bases__[0] if hasattr(NormalisedTelemetry, '__bases__') else object):  # type: ignore[misc]
    pass


from pydantic import BaseModel


class IngestRequest(BaseModel):
    asset_id: UUID
    intervals: list[TelemetryInterval]
    period_start: datetime | None = None
    period_end: datetime | None = None


class IngestResponse(BaseModel):
    normalised: NormalisedTelemetry
    quality: dict


@router.post("/ingest", response_model=IngestResponse)
async def ingest_telemetry(body: IngestRequest) -> IngestResponse:
    """
    Ingest raw telemetry intervals, normalise them, and return quality analysis.

    The quality report flags missing signals (SoC, temperature) and data gaps
    that would limit settlement reconciliation and degradation modelling.
    """
    normalised, quality = _normaliser.normalise(
        asset_id=body.asset_id,
        raw_intervals=body.intervals,
        period_start=body.period_start,
        period_end=body.period_end,
    )
    return IngestResponse(
        normalised=normalised,
        quality={
            "total_intervals": quality.total_intervals,
            "high_confidence_pct": round(quality.high_confidence_pct, 2),
            "soc_coverage_pct": quality.soc_coverage_pct,
            "temperature_coverage_pct": quality.temperature_coverage_pct,
            "gap_count": len(quality.gap_intervals),
            "finding_count": len(quality.findings),
            "findings": [
                {
                    "interval_start": f.interval_start.isoformat(),
                    "signal": f.signal,
                    "type": f.finding_type,
                    "description": f.description,
                    "severity": f.severity.value,
                }
                for f in quality.findings
            ],
        },
    )
