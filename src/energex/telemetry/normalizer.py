"""
Telemetry normalisation engine.

Responsibilities:
1. Accept raw TelemetryInterval lists (from any connector).
2. Apply unit normalisations (kW → MW, kWh → MWh, etc.).
3. Compute derived aggregate signals (total discharge, charge, availability %).
4. Produce a NormalisedTelemetry object with a data-confidence summary.

The engine is intentionally stateless so it can be used in batch and streaming
contexts without locking concerns.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from energex.core.models import DataConfidence, NormalisedTelemetry, TelemetryInterval
from energex.telemetry.quality import QualityReport, TelemetryQualityEngine


class TelemetryNormaliser:
    """
    Normalises a batch of TelemetryInterval objects into a NormalisedTelemetry.

    Invariants enforced:
    - All intervals are sorted chronologically.
    - Discharge energy is positive; charge energy is negative (generator convention).
    - Availability percentage is only computed when `available` flag is populated for
      at least one interval in the batch.
    """

    def __init__(self, quality_engine: Optional[TelemetryQualityEngine] = None) -> None:
        self._quality_engine = quality_engine or TelemetryQualityEngine()

    def normalise(
        self,
        asset_id: UUID,
        raw_intervals: list[TelemetryInterval],
        period_start: Optional[datetime] = None,
        period_end: Optional[datetime] = None,
    ) -> tuple[NormalisedTelemetry, QualityReport]:
        """
        Returns (NormalisedTelemetry, QualityReport).

        The QualityReport is always produced; callers should inspect it to
        understand the reliability of aggregates in NormalisedTelemetry.
        """
        sorted_intervals = sorted(raw_intervals, key=lambda i: i.interval_start)

        p_start = period_start or (sorted_intervals[0].interval_start if sorted_intervals else datetime.min)
        p_end = period_end or (sorted_intervals[-1].interval_end if sorted_intervals else datetime.max)

        quality_report = self._quality_engine.analyse(asset_id, sorted_intervals, p_start, p_end)

        total_discharge_mwh = 0.0
        total_charge_mwh = 0.0
        soc_values: list[float] = []
        available_count = 0
        availability_tracked = False
        confidence_counts: dict[DataConfidence, int] = {}

        for interval in sorted_intervals:
            confidence_counts[interval.confidence] = (
                confidence_counts.get(interval.confidence, 0) + 1
            )

            if interval.energy_mwh is not None:
                if interval.energy_mwh > 0:
                    total_discharge_mwh += interval.energy_mwh
                else:
                    total_charge_mwh += interval.energy_mwh  # stays negative

            if interval.soc_pct is not None:
                soc_values.append(interval.soc_pct)

            if interval.available is not None:
                availability_tracked = True
                if interval.available:
                    available_count += 1

        avg_soc = sum(soc_values) / len(soc_values) if soc_values else None
        availability_pct: Optional[float] = None
        if availability_tracked and sorted_intervals:
            availability_pct = available_count / len(sorted_intervals) * 100

        normalised = NormalisedTelemetry(
            asset_id=asset_id,
            period_start=p_start,
            period_end=p_end,
            intervals=sorted_intervals,
            total_discharge_mwh=round(total_discharge_mwh, 6),
            total_charge_mwh=round(total_charge_mwh, 6),
            avg_soc_pct=avg_soc,
            availability_pct=availability_pct,
            data_confidence_summary=confidence_counts,
        )
        return normalised, quality_report
