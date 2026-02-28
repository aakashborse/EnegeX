"""
Telemetry data-quality engine.

Detects:
- Missing intervals (gaps in the time series)
- Implausible signal values (frozen data, out-of-range readings)
- Inconsistency between SCADA energy and metered energy

All findings are non-destructive: the engine annotates intervals and produces
a quality report; it does not modify the underlying data.

Motivation: NYSERDA found that for many BESS sites SoC was missing entirely,
temperature was not tracked, and interval consistency issues made it hard to
separate real behaviour from data-feed problems (NYSERDA 2024). EPRI similarly
documented non-uniform and inconsistent data across reporting entities.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional
from uuid import UUID

from energex.core.models import DataConfidence, TelemetryInterval

# Thresholds for plausibility checks
_SOC_JUMP_THRESHOLD_PCT = 30.0       # SoC change > this in one interval → suspicious
_FROZEN_SIGNAL_WINDOW = 6            # N consecutive identical readings → suspect frozen
_SCADA_METER_TOLERANCE_PCT = 2.0     # Max acceptable SCADA vs meter discrepancy (%)


@dataclass
class QualityFinding:
    interval_start: datetime
    signal: str
    finding_type: str          # "MISSING", "OUT_OF_RANGE", "FROZEN", "INCONSISTENT"
    description: str
    severity: DataConfidence   # LOW = critical; MEDIUM = warning


@dataclass
class QualityReport:
    asset_id: UUID
    period_start: datetime
    period_end: datetime
    total_intervals: int
    intervals_by_confidence: dict[DataConfidence, int] = field(default_factory=dict)
    findings: list[QualityFinding] = field(default_factory=list)
    gap_intervals: list[tuple[datetime, datetime]] = field(default_factory=list)  # (start, end)

    @property
    def high_confidence_pct(self) -> float:
        n_high = self.intervals_by_confidence.get(DataConfidence.HIGH, 0)
        return n_high / self.total_intervals * 100 if self.total_intervals else 0.0

    @property
    def has_soc_data(self) -> bool:
        """True if SoC is present for at least some intervals (NYSERDA benchmark)."""
        return DataConfidence.HIGH in self.intervals_by_confidence or any(
            f.signal == "soc_pct" for f in self.findings
        )

    @property
    def soc_coverage_pct(self) -> Optional[float]:
        """Fraction of intervals where SoC is populated."""
        return self._coverage("soc_pct")

    @property
    def temperature_coverage_pct(self) -> Optional[float]:
        return self._coverage("avg_cell_temp_c")

    def _coverage(self, signal: str) -> Optional[float]:
        if self.total_intervals == 0:
            return None
        missing = sum(1 for f in self.findings if f.signal == signal and f.finding_type == "MISSING")
        return (1 - missing / self.total_intervals) * 100


class TelemetryQualityEngine:
    """
    Analyses a list of TelemetryInterval objects and produces a QualityReport.

    Design principle: provide value even with partial data.  The engine
    prioritises finding and flagging problems rather than silently discarding
    data, so operators can take action before gaps become revenue leakage.
    """

    def __init__(
        self,
        expected_resolution_minutes: int = 5,
        soc_warning_margin_pct: float = 5.0,
    ) -> None:
        self._resolution = expected_resolution_minutes
        self._soc_warning_margin = soc_warning_margin_pct

    def analyse(
        self,
        asset_id: UUID,
        intervals: list[TelemetryInterval],
        period_start: Optional[datetime] = None,
        period_end: Optional[datetime] = None,
    ) -> QualityReport:
        if not intervals:
            return QualityReport(
                asset_id=asset_id,
                period_start=period_start or datetime.min,
                period_end=period_end or datetime.max,
                total_intervals=0,
                intervals_by_confidence={DataConfidence.ABSENT: 0},
            )

        sorted_intervals = sorted(intervals, key=lambda i: i.interval_start)
        p_start = period_start or sorted_intervals[0].interval_start
        p_end = period_end or sorted_intervals[-1].interval_end

        report = QualityReport(
            asset_id=asset_id,
            period_start=p_start,
            period_end=p_end,
            total_intervals=len(sorted_intervals),
        )

        # Count by confidence
        for interval in sorted_intervals:
            report.intervals_by_confidence[interval.confidence] = (
                report.intervals_by_confidence.get(interval.confidence, 0) + 1
            )

        # Detect gaps
        self._detect_gaps(sorted_intervals, p_start, p_end, report)

        # Per-signal checks
        self._check_soc(sorted_intervals, report)
        self._check_temperature(sorted_intervals, report)
        self._check_power_plausibility(sorted_intervals, report)
        self._check_metering_consistency(sorted_intervals, report)

        return report

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _detect_gaps(
        self,
        intervals: list[TelemetryInterval],
        period_start: datetime,
        period_end: datetime,
        report: QualityReport,
    ) -> None:
        expected_delta = timedelta(minutes=self._resolution)
        tolerance = timedelta(seconds=30)

        prev_end = period_start
        for interval in intervals:
            gap = interval.interval_start - prev_end
            if gap > expected_delta + tolerance:
                report.gap_intervals.append((prev_end, interval.interval_start))
                report.findings.append(
                    QualityFinding(
                        interval_start=prev_end,
                        signal="all",
                        finding_type="MISSING",
                        description=(
                            f"Gap of {gap.total_seconds()/60:.1f} min "
                            f"({prev_end.isoformat()} → {interval.interval_start.isoformat()})"
                        ),
                        severity=DataConfidence.LOW,
                    )
                )
            prev_end = interval.interval_end

        # Trailing gap
        if prev_end < period_end - expected_delta - tolerance:
            report.gap_intervals.append((prev_end, period_end))

    def _check_soc(self, intervals: list[TelemetryInterval], report: QualityReport) -> None:
        prev_soc: Optional[float] = None
        for interval in intervals:
            if interval.soc_pct is None:
                report.findings.append(
                    QualityFinding(
                        interval_start=interval.interval_start,
                        signal="soc_pct",
                        finding_type="MISSING",
                        description="SoC not reported (limits degradation model accuracy)",
                        severity=DataConfidence.LOW,
                    )
                )
                prev_soc = None
                continue

            if prev_soc is not None:
                jump = abs(interval.soc_pct - prev_soc)
                if jump > _SOC_JUMP_THRESHOLD_PCT:
                    report.findings.append(
                        QualityFinding(
                            interval_start=interval.interval_start,
                            signal="soc_pct",
                            finding_type="OUT_OF_RANGE",
                            description=(
                                f"SoC jumped {jump:.1f}% in one interval "
                                f"({prev_soc:.1f}% → {interval.soc_pct:.1f}%)"
                            ),
                            severity=DataConfidence.MEDIUM,
                        )
                    )
            prev_soc = interval.soc_pct

        # Detect frozen SoC
        self._detect_frozen(intervals, "soc_pct", report)

    def _check_temperature(self, intervals: list[TelemetryInterval], report: QualityReport) -> None:
        for interval in intervals:
            if interval.avg_cell_temp_c is None:
                report.findings.append(
                    QualityFinding(
                        interval_start=interval.interval_start,
                        signal="avg_cell_temp_c",
                        finding_type="MISSING",
                        description="Cell temperature not reported (limits degradation model accuracy)",
                        severity=DataConfidence.LOW,
                    )
                )

    def _check_power_plausibility(
        self, intervals: list[TelemetryInterval], report: QualityReport
    ) -> None:
        self._detect_frozen(intervals, "power_mw", report)

    def _check_metering_consistency(
        self, intervals: list[TelemetryInterval], report: QualityReport
    ) -> None:
        """Flag intervals where revenue-grade metering diverges from SCADA energy."""
        for interval in intervals:
            if interval.energy_mwh is None or interval.metered_energy_mwh is None:
                continue
            if abs(interval.energy_mwh) < 1e-6:
                continue
            discrepancy_pct = (
                abs(interval.metered_energy_mwh - interval.energy_mwh)
                / abs(interval.energy_mwh)
                * 100
            )
            if discrepancy_pct > _SCADA_METER_TOLERANCE_PCT:
                report.findings.append(
                    QualityFinding(
                        interval_start=interval.interval_start,
                        signal="metered_energy_mwh",
                        finding_type="INCONSISTENT",
                        description=(
                            f"SCADA energy {interval.energy_mwh:.4f} MWh vs "
                            f"revenue-grade meter {interval.metered_energy_mwh:.4f} MWh "
                            f"({discrepancy_pct:.2f}% discrepancy)"
                        ),
                        severity=DataConfidence.MEDIUM,
                    )
                )

    def _detect_frozen(
        self,
        intervals: list[TelemetryInterval],
        signal: str,
        report: QualityReport,
    ) -> None:
        """Detect runs of identical consecutive values (stuck sensor / data-feed issue)."""
        run: list[TelemetryInterval] = []
        last_val: object = object()  # sentinel

        def flush_run() -> None:
            if len(run) >= _FROZEN_SIGNAL_WINDOW:
                report.findings.append(
                    QualityFinding(
                        interval_start=run[0].interval_start,
                        signal=signal,
                        finding_type="FROZEN",
                        description=(
                            f"{signal} unchanged for {len(run)} consecutive intervals "
                            f"(value={getattr(run[0], signal)})"
                        ),
                        severity=DataConfidence.MEDIUM,
                    )
                )

        for interval in intervals:
            val = getattr(interval, signal)
            if val is None:
                flush_run()
                run = []
                last_val = object()
                continue
            if val == last_val:
                run.append(interval)
            else:
                flush_run()
                run = [interval]
                last_val = val
        flush_run()
