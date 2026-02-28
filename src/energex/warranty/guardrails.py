"""
Warranty and degradation guardrail engine.

Checks each telemetry interval against the asset's WarrantyEnvelope and
produces per-interval WarrantyCheck objects and a period-level DegradationSummary.

Key motivations:
- NYSERDA found SoC was missing for 33 of 42 sites → degradation models are
  severely under-constrained without this signal.
- Temperature was not tracked at all in the same dataset.
- The engine explicitly handles "data insufficiency" and sets
  estimated_capacity_fade_pct = None rather than producing a misleading estimate,
  consistent with NYSERDA's recommendation to improve data collection.

Degradation model:
  Uses a simplified Arrhenius-influenced approach (temperature accelerates fade)
  and a throughput-based fade term.  This is intentionally conservative; operators
  should treat the output as an order-of-magnitude indicator, not an accounting truth.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Optional
from uuid import UUID

from energex.core.models import (
    DataConfidence,
    DegradationSummary,
    NormalisedTelemetry,
    TelemetryInterval,
    WarrantyBreachSeverity,
    WarrantyCheck,
    WarrantyEnvelope,
)
from energex.core.config import settings

# Simplified capacity fade constants (empirical / representative, not OEM-specific)
_THROUGHPUT_FADE_PCT_PER_MWH_PER_MWH = 0.0002   # 0.02% capacity fade per MWh / rated MWh
_TEMP_REFERENCE_C = 25.0                          # Arrhenius reference temperature
_TEMP_ACCELERATION_FACTOR = 2.0                   # Approximate doubling per ~10°C (Arrhenius)


class WarrantyGuardrailEngine:
    """
    Evaluates telemetry against warranty envelopes.

    Design principle: produce useful output even when telemetry is incomplete.
    When critical signals are absent, the engine returns ABSENT confidence
    indicators rather than masking the data gap.
    """

    def __init__(
        self,
        soc_warning_margin_pct: Optional[float] = None,
        temp_warning_margin_c: Optional[float] = None,
    ) -> None:
        self._soc_margin = soc_warning_margin_pct or settings.soc_warning_margin_pct
        self._temp_margin = temp_warning_margin_c or settings.temp_warning_margin_c

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def check_interval(
        self,
        interval: TelemetryInterval,
        envelope: WarrantyEnvelope,
    ) -> WarrantyCheck:
        """Check a single telemetry interval against the warranty envelope."""
        violations: list[str] = []
        severity = WarrantyBreachSeverity.OK

        def _escalate(new: WarrantyBreachSeverity) -> None:
            nonlocal severity
            if new == WarrantyBreachSeverity.BREACH:
                severity = WarrantyBreachSeverity.BREACH
            elif new == WarrantyBreachSeverity.WARNING and severity == WarrantyBreachSeverity.OK:
                severity = WarrantyBreachSeverity.WARNING

        # SoC checks
        if interval.soc_pct is not None:
            if interval.soc_pct < envelope.min_soc_pct:
                violations.append(
                    f"SoC {interval.soc_pct:.1f}% below minimum {envelope.min_soc_pct:.1f}%"
                )
                _escalate(WarrantyBreachSeverity.BREACH)
            elif interval.soc_pct < envelope.min_soc_pct + self._soc_margin:
                violations.append(
                    f"SoC {interval.soc_pct:.1f}% approaching minimum {envelope.min_soc_pct:.1f}%"
                )
                _escalate(WarrantyBreachSeverity.WARNING)

            if interval.soc_pct > envelope.max_soc_pct:
                violations.append(
                    f"SoC {interval.soc_pct:.1f}% above maximum {envelope.max_soc_pct:.1f}%"
                )
                _escalate(WarrantyBreachSeverity.BREACH)
            elif interval.soc_pct > envelope.max_soc_pct - self._soc_margin:
                violations.append(
                    f"SoC {interval.soc_pct:.1f}% approaching maximum {envelope.max_soc_pct:.1f}%"
                )
                _escalate(WarrantyBreachSeverity.WARNING)

        # Temperature checks
        power = interval.power_mw
        is_charging = power is not None and power < 0
        is_discharging = power is not None and power > 0

        temp = interval.max_cell_temp_c or interval.avg_cell_temp_c
        if temp is not None:
            if is_charging and envelope.max_charge_temp_c is not None:
                if temp > envelope.max_charge_temp_c:
                    violations.append(
                        f"Cell temp {temp:.1f}°C exceeds max charge temp {envelope.max_charge_temp_c:.1f}°C"
                    )
                    _escalate(WarrantyBreachSeverity.BREACH)
                elif temp > envelope.max_charge_temp_c - self._temp_margin:
                    violations.append(
                        f"Cell temp {temp:.1f}°C approaching max charge temp"
                    )
                    _escalate(WarrantyBreachSeverity.WARNING)

            if is_discharging and envelope.max_discharge_temp_c is not None:
                if temp > envelope.max_discharge_temp_c:
                    violations.append(
                        f"Cell temp {temp:.1f}°C exceeds max discharge temp {envelope.max_discharge_temp_c:.1f}°C"
                    )
                    _escalate(WarrantyBreachSeverity.BREACH)

            if envelope.min_operating_temp_c is not None and temp < envelope.min_operating_temp_c:
                violations.append(
                    f"Cell temp {temp:.1f}°C below minimum operating temp {envelope.min_operating_temp_c:.1f}°C"
                )
                _escalate(WarrantyBreachSeverity.BREACH)

        lifecycle_cost = self._estimate_lifecycle_cost(interval)

        return WarrantyCheck(
            asset_id=interval.asset_id,
            interval_start=interval.interval_start,
            interval_end=interval.interval_end,
            severity=severity,
            violations=violations,
            lifecycle_cost_indicator=lifecycle_cost,
        )

    def check_period(
        self,
        telemetry: NormalisedTelemetry,
        envelope: WarrantyEnvelope,
        rated_energy_mwh: float,
        ytd_throughput_mwh: float = 0.0,
    ) -> DegradationSummary:
        """
        Produce a DegradationSummary for a normalised telemetry period.

        ytd_throughput_mwh: cumulative throughput before this period
        (for annual limit tracking).
        """
        checks = [self.check_interval(i, envelope) for i in telemetry.intervals]

        soc_violations = sum(
            1
            for c in checks
            if any("SoC" in v and "below minimum" in v or "above maximum" in v for v in c.violations)
        )
        thermal_violations = sum(
            1 for c in checks if any("temp" in v.lower() and "exceed" in v for v in c.violations)
        )

        # Throughput: use discharge energy in absolute terms
        throughput = abs(telemetry.total_discharge_mwh) + abs(telemetry.total_charge_mwh) / 2

        utilisation_pct: Optional[float] = None
        if envelope.max_annual_throughput_mwh:
            period_share = self._annual_fraction(telemetry.period_start, telemetry.period_end)
            annual_budget = envelope.max_annual_throughput_mwh * period_share
            utilisation_pct = throughput / annual_budget * 100 if annual_budget > 0 else None

        # Capacity fade estimate (requires SoC + temperature)
        has_soc = telemetry.avg_soc_pct is not None
        has_temp = any(i.avg_cell_temp_c is not None for i in telemetry.intervals)
        data_suff = DataConfidence.HIGH

        fade_pct: Optional[float] = None
        if not has_soc:
            data_suff = DataConfidence.LOW
            # Cannot compute without SoC (NYSERDA finding)
        elif not has_temp:
            data_suff = DataConfidence.MEDIUM
            # Throughput-only estimate without thermal correction
            fade_pct = self._throughput_fade(throughput, rated_energy_mwh)
        else:
            avg_temp = self._mean_temp(telemetry.intervals)
            fade_pct = self._throughput_fade(throughput, rated_energy_mwh, avg_temp)

        return DegradationSummary(
            asset_id=telemetry.asset_id,
            period_start=telemetry.period_start,
            period_end=telemetry.period_end,
            throughput_mwh=round(throughput, 4),
            throughput_utilisation_pct=utilisation_pct,
            soc_violations=soc_violations,
            thermal_violations=thermal_violations,
            estimated_capacity_fade_pct=round(fade_pct, 6) if fade_pct is not None else None,
            data_sufficiency=data_suff,
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _estimate_lifecycle_cost(self, interval: TelemetryInterval) -> Optional[float]:
        """
        Rough lifecycle cost indicator ($/MWh cycled) based on thermal acceleration.

        Returns None if critical inputs are missing.
        """
        if interval.energy_mwh is None or interval.avg_cell_temp_c is None:
            return None
        energy = abs(interval.energy_mwh)
        if energy < 1e-6:
            return None
        temp_accel = _TEMP_ACCELERATION_FACTOR ** (
            (interval.avg_cell_temp_c - _TEMP_REFERENCE_C) / 10.0
        )
        # Indicative only; assumes ~$150/kWh replacement cost and 5000 full-cycle life
        base_cost_per_mwh = 150_000 / 5_000  # = $30/MWh at reference temp
        return round(base_cost_per_mwh * temp_accel, 2)

    @staticmethod
    def _throughput_fade(
        throughput_mwh: float,
        rated_energy_mwh: float,
        avg_temp_c: Optional[float] = None,
    ) -> float:
        """Simplified capacity fade estimate (%)."""
        if rated_energy_mwh <= 0:
            return 0.0
        base = throughput_mwh / rated_energy_mwh * _THROUGHPUT_FADE_PCT_PER_MWH_PER_MWH * 100
        if avg_temp_c is not None:
            temp_accel = _TEMP_ACCELERATION_FACTOR ** ((avg_temp_c - _TEMP_REFERENCE_C) / 10.0)
            base *= temp_accel
        return base

    @staticmethod
    def _annual_fraction(start: datetime, end: datetime) -> float:
        duration_s = (end - start).total_seconds()
        return duration_s / (365.25 * 24 * 3600)

    @staticmethod
    def _mean_temp(intervals: list[TelemetryInterval]) -> Optional[float]:
        temps = [i.avg_cell_temp_c for i in intervals if i.avg_cell_temp_c is not None]
        return sum(temps) / len(temps) if temps else None
