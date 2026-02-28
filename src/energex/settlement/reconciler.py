"""
Settlement reconciliation engine.

Reconciles:
  1. Expected revenue → derived from MarketAward + NormalisedTelemetry
  2. Settled revenue → from SettlementLineItem (parsed ISO statement)

Outputs a ReconciliationReport per asset per period, including:
  - Per-interval variances with attributed root cause
  - Clawback (rescind) totals
  - Data-confidence weighting

CAISO evidence motivating this module:
  - ~$8.4M in BCR payments rescinded in CAISO 2022 (single-year clawback event).
  - BCR = ~7% of total net battery revenues in 2023.
  - Revenue range $40-$239/kW-year in 2022 (6x spread) implies large value at
    stake in operational and settlement decisions.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Optional
from uuid import UUID

from energex.core.models import (
    ChargeCodeCategory,
    DataConfidence,
    MarketAward,
    NormalisedTelemetry,
    ReconciliationReport,
    SettlementLineItem,
    SettlementVariance,
    VarianceSource,
)

# Thresholds
_LARGE_VARIANCE_THRESHOLD_PCT = 5.0   # Variance > X% of expected → flag for review
_CLAWBACK_REVENUE_SIGN = -1.0         # Clawback lines are negative


def _interval_key(start: datetime, end: datetime, category: ChargeCodeCategory) -> str:
    return f"{start.isoformat()}|{end.isoformat()}|{category.value}"


def _attribute_variance(
    variance: float,
    expected: float,
    telemetry_confidence: DataConfidence,
    category: ChargeCodeCategory,
    is_resettlement: bool,
) -> VarianceSource:
    """
    Heuristic attribution of settlement variances to likely root causes.

    Priority order (from most to least definitive):
    1. Resettlement / tariff change → CLAWBACK / MARKET_RULE_CHANGE
    2. Low telemetry confidence → TELEMETRY_GAP or METERING
    3. Dispatch-category variance → DISPATCH_CONSTRAINT
    4. Fallback → UNKNOWN
    """
    if is_resettlement and variance < 0:
        return VarianceSource.CLAWBACK

    if abs(expected) > 0 and abs(variance / expected) > 0.20:
        if telemetry_confidence in (DataConfidence.LOW, DataConfidence.ABSENT):
            return VarianceSource.TELEMETRY_GAP
        if telemetry_confidence == DataConfidence.MEDIUM:
            return VarianceSource.METERING

    if is_resettlement:
        return VarianceSource.MARKET_RULE_CHANGE

    if category in (
        ChargeCodeCategory.REGULATION_UP,
        ChargeCodeCategory.REGULATION_DOWN,
        ChargeCodeCategory.SPINNING_RESERVE,
    ):
        return VarianceSource.DISPATCH_CONSTRAINT

    if telemetry_confidence == DataConfidence.MEDIUM:
        return VarianceSource.METERING

    return VarianceSource.UNKNOWN


class SettlementReconciler:
    """
    Matches market awards and settlement line items and produces variance reports.

    Usage:
        reconciler = SettlementReconciler()
        report = reconciler.reconcile(
            asset_id=...,
            period_start=...,
            period_end=...,
            awards=parsed_awards,
            line_items=parsed_statement,
            telemetry=normalised_telemetry,  # optional, improves attribution
        )
    """

    def reconcile(
        self,
        asset_id: UUID,
        period_start: datetime,
        period_end: datetime,
        awards: list[MarketAward],
        line_items: list[SettlementLineItem],
        telemetry: Optional[NormalisedTelemetry] = None,
    ) -> ReconciliationReport:
        # Build lookups keyed by (interval_start, interval_end, category)
        award_index: dict[str, list[MarketAward]] = defaultdict(list)
        for award in awards:
            award_index[_interval_key(award.interval_start, award.interval_end, award.category)].append(
                award
            )

        # Track statement IDs seen
        statement_ids: set[str] = set()
        variances: list[SettlementVariance] = []
        total_settled = 0.0
        total_expected = 0.0
        total_clawback = 0.0

        # Telemetry confidence lookup (interval_start → confidence)
        telem_confidence: dict[datetime, DataConfidence] = {}
        if telemetry:
            for interval in telemetry.intervals:
                telem_confidence[interval.interval_start] = interval.confidence

        for item in line_items:
            if item.asset_id != asset_id:
                continue
            if not (period_start <= item.interval_start < period_end):
                continue

            statement_ids.add(item.statement_id)
            is_resettlement = item.statement_version > 1

            key = _interval_key(item.interval_start, item.interval_end, item.category)
            matched_awards = award_index.get(key, [])

            expected = sum(a.expected_revenue for a in matched_awards)
            settled = item.settled_revenue

            total_settled += settled
            total_expected += expected

            if item.is_clawback:
                total_clawback += settled  # settled is negative for clawbacks

            t_confidence = telem_confidence.get(item.interval_start, DataConfidence.HIGH)
            if not matched_awards:
                # No award found: likely metering-only or market rule divergence
                attributed = (
                    VarianceSource.CLAWBACK if item.is_clawback else VarianceSource.MARKET_RULE_CHANGE
                )
            else:
                attributed = _attribute_variance(
                    variance=settled - expected,
                    expected=expected,
                    telemetry_confidence=t_confidence,
                    category=item.category,
                    is_resettlement=is_resettlement,
                )

            variance_pct = (
                abs((settled - expected) / expected * 100) if abs(expected) > 1e-9 else 0.0
            )
            notes: Optional[str] = None
            if item.is_clawback:
                notes = f"Clawback/rescind on statement_id={item.statement_id} v{item.statement_version}"
            elif variance_pct > _LARGE_VARIANCE_THRESHOLD_PCT:
                notes = f"Large variance: {variance_pct:.1f}% of expected. Attributed: {attributed.value}"

            variances.append(
                SettlementVariance(
                    asset_id=asset_id,
                    interval_start=item.interval_start,
                    interval_end=item.interval_end,
                    category=item.category,
                    expected_revenue=expected,
                    settled_revenue=settled,
                    variance=settled - expected,
                    attributed_source=attributed,
                    confidence=t_confidence,
                    notes=notes,
                )
            )

        # Also flag awards that have no corresponding settlement line item
        settled_keys = {
            _interval_key(i.interval_start, i.interval_end, i.category)
            for i in line_items
            if period_start <= i.interval_start < period_end
        }
        for award in awards:
            if award.asset_id != asset_id:
                continue
            key = _interval_key(award.interval_start, award.interval_end, award.category)
            if key not in settled_keys:
                total_expected += award.expected_revenue
                variances.append(
                    SettlementVariance(
                        asset_id=asset_id,
                        interval_start=award.interval_start,
                        interval_end=award.interval_end,
                        category=award.category,
                        expected_revenue=award.expected_revenue,
                        settled_revenue=0.0,
                        variance=-award.expected_revenue,
                        attributed_source=VarianceSource.UNKNOWN,
                        confidence=telem_confidence.get(award.interval_start, DataConfidence.HIGH),
                        notes="Award found but no matching settlement line item",
                    )
                )

        n_high = sum(1 for v in variances if v.confidence == DataConfidence.HIGH)
        high_conf_pct = n_high / len(variances) if variances else None

        return ReconciliationReport(
            asset_id=asset_id,
            period_start=period_start,
            period_end=period_end,
            statement_ids=sorted(statement_ids),
            total_expected_revenue=round(total_expected, 4),
            total_settled_revenue=round(total_settled, 4),
            total_variance=round(total_settled - total_expected, 4),
            total_clawback=round(total_clawback, 4),
            variances=variances,
            high_confidence_variance_pct=high_conf_pct,
        )
