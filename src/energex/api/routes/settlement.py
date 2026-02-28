"""Settlement reconciliation endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from energex.core.models import MarketAward, NormalisedTelemetry, ReconciliationReport, SettlementLineItem
from energex.settlement.parsers.caiso import CaisoSettlementParser
from energex.settlement.reconciler import SettlementReconciler

router = APIRouter(prefix="/settlement", tags=["Settlement"])

_reconciler = SettlementReconciler()
_parsers = {"CAISO": CaisoSettlementParser()}


class ReconcileRequest(BaseModel):
    asset_id: UUID
    market: str
    period_start: datetime
    period_end: datetime
    raw_awards: list[dict[str, Any]]
    raw_statement: list[dict[str, Any]]
    telemetry: NormalisedTelemetry | None = None


@router.post("/reconcile", response_model=ReconciliationReport)
async def reconcile_settlement(body: ReconcileRequest) -> ReconciliationReport:
    """
    Parse raw market awards and settlement statements, then reconcile them.

    Returns a ReconciliationReport with per-interval variances, clawback totals,
    and attributed root causes.
    """
    parser = _parsers.get(body.market.upper())
    if not parser:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported market '{body.market}'. Supported: {list(_parsers.keys())}",
        )

    awards = parser.parse_awards(body.raw_awards, body.asset_id)
    line_items = parser.parse_statement(body.raw_statement, body.asset_id)

    report = _reconciler.reconcile(
        asset_id=body.asset_id,
        period_start=body.period_start,
        period_end=body.period_end,
        awards=awards,
        line_items=line_items,
        telemetry=body.telemetry,
    )
    return report
