"""Tests for the warranty guardrail and degradation engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from energex.core.models import (
    DataConfidence,
    NormalisedTelemetry,
    TelemetryInterval,
    WarrantyBreachSeverity,
    WarrantyEnvelope,
)
from energex.warranty.guardrails import WarrantyGuardrailEngine

BASE = datetime(2024, 6, 1, tzinfo=timezone.utc)


def _envelope(asset_id, min_soc=10.0, max_soc=95.0, max_charge_temp=45.0, max_throughput=10_000.0):
    return WarrantyEnvelope(
        asset_id=asset_id,
        vendor="TestOEM",
        min_soc_pct=min_soc,
        max_soc_pct=max_soc,
        max_charge_temp_c=max_charge_temp,
        max_discharge_temp_c=50.0,
        min_operating_temp_c=-10.0,
        max_annual_throughput_mwh=max_throughput,
        warranty_start=BASE,
        warranty_end=BASE + timedelta(days=3650),
    )


def _interval(asset_id, soc=50.0, temp=25.0, power=10.0, offset_min=0):
    start = BASE + timedelta(minutes=offset_min)
    end = start + timedelta(minutes=5)
    energy = power * 5 / 60
    return TelemetryInterval(
        asset_id=asset_id,
        interval_start=start,
        interval_end=end,
        power_mw=power,
        energy_mwh=energy,
        soc_pct=soc,
        avg_cell_temp_c=temp,
        available=True,
    )


class TestWarrantyGuardrailEngine:
    def test_ok_when_within_limits(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine()
        interval = _interval(asset_id, soc=50.0, temp=25.0)
        check = engine.check_interval(interval, _envelope(asset_id))
        assert check.severity == WarrantyBreachSeverity.OK
        assert len(check.violations) == 0

    def test_soc_below_min_is_breach(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine()
        interval = _interval(asset_id, soc=5.0)  # min is 10%
        check = engine.check_interval(interval, _envelope(asset_id))
        assert check.severity == WarrantyBreachSeverity.BREACH
        assert any("below minimum" in v for v in check.violations)

    def test_soc_warning_zone(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine(soc_warning_margin_pct=5.0)
        interval = _interval(asset_id, soc=12.0)  # min=10, within 5% margin
        check = engine.check_interval(interval, _envelope(asset_id))
        assert check.severity == WarrantyBreachSeverity.WARNING

    def test_soc_above_max_is_breach(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine()
        interval = _interval(asset_id, soc=97.0)  # max is 95%
        check = engine.check_interval(interval, _envelope(asset_id))
        assert check.severity == WarrantyBreachSeverity.BREACH

    def test_high_charge_temp_breach(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine()
        # Charging (negative power) at 50°C > max_charge_temp=45°C
        interval = _interval(asset_id, temp=50.0, power=-10.0)
        check = engine.check_interval(interval, _envelope(asset_id))
        assert check.severity == WarrantyBreachSeverity.BREACH

    def test_lifecycle_cost_none_without_temp(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine()
        start = BASE
        end = start + timedelta(minutes=5)
        interval = TelemetryInterval(
            asset_id=asset_id,
            interval_start=start,
            interval_end=end,
            power_mw=10.0,
            energy_mwh=10 * 5 / 60,
            soc_pct=50.0,
            avg_cell_temp_c=None,  # missing temperature
        )
        check = engine.check_interval(interval, _envelope(asset_id))
        assert check.lifecycle_cost_indicator is None

    def test_degradation_summary_low_confidence_without_soc(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine()
        start = BASE
        end = start + timedelta(minutes=5)
        interval = TelemetryInterval(
            asset_id=asset_id,
            interval_start=start,
            interval_end=end,
            power_mw=10.0,
            energy_mwh=10 * 5 / 60,
            soc_pct=None,  # SoC missing (NYSERDA scenario)
            avg_cell_temp_c=25.0,
        )
        telemetry = NormalisedTelemetry(
            asset_id=asset_id,
            period_start=start,
            period_end=end,
            intervals=[interval],
            total_discharge_mwh=10 * 5 / 60,
            total_charge_mwh=0.0,
        )
        summary = engine.check_period(telemetry, _envelope(asset_id), rated_energy_mwh=100.0)
        assert summary.data_sufficiency == DataConfidence.LOW
        assert summary.estimated_capacity_fade_pct is None  # Cannot compute without SoC

    def test_degradation_summary_medium_confidence_without_temp(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine()
        start = BASE
        end = start + timedelta(hours=1)
        intervals = []
        for i in range(12):
            s = start + timedelta(minutes=i * 5)
            e = s + timedelta(minutes=5)
            intervals.append(
                TelemetryInterval(
                    asset_id=asset_id,
                    interval_start=s,
                    interval_end=e,
                    power_mw=10.0,
                    energy_mwh=10 * 5 / 60,
                    soc_pct=50.0,
                    avg_cell_temp_c=None,  # temperature missing
                )
            )
        telemetry = NormalisedTelemetry(
            asset_id=asset_id,
            period_start=start,
            period_end=end,
            intervals=intervals,
            total_discharge_mwh=sum(10 * 5 / 60 for _ in range(12)),
            total_charge_mwh=0.0,
            avg_soc_pct=50.0,
        )
        summary = engine.check_period(telemetry, _envelope(asset_id), rated_energy_mwh=100.0)
        assert summary.data_sufficiency == DataConfidence.MEDIUM
        # Throughput-only estimate is provided even without temperature
        assert summary.estimated_capacity_fade_pct is not None
        assert summary.estimated_capacity_fade_pct > 0

    def test_degradation_full_data(self):
        asset_id = uuid4()
        engine = WarrantyGuardrailEngine()
        start = BASE
        end = start + timedelta(hours=1)
        intervals = [
            _interval(asset_id, soc=50.0, temp=30.0, power=10.0, offset_min=i * 5)
            for i in range(12)
        ]
        telemetry = NormalisedTelemetry(
            asset_id=asset_id,
            period_start=start,
            period_end=end,
            intervals=intervals,
            total_discharge_mwh=sum(10 * 5 / 60 for _ in range(12)),
            total_charge_mwh=0.0,
            avg_soc_pct=50.0,
        )
        summary = engine.check_period(telemetry, _envelope(asset_id), rated_energy_mwh=100.0)
        assert summary.data_sufficiency == DataConfidence.HIGH
        assert summary.estimated_capacity_fade_pct is not None
        # At 30°C (above 25°C reference), fade should be accelerated
        # Compare to identical run at 25°C
        telemetry_ref = NormalisedTelemetry(
            asset_id=asset_id,
            period_start=start,
            period_end=end,
            intervals=[_interval(asset_id, temp=25.0, offset_min=i * 5) for i in range(12)],
            total_discharge_mwh=sum(10 * 5 / 60 for _ in range(12)),
            total_charge_mwh=0.0,
            avg_soc_pct=50.0,
        )
        summary_ref = engine.check_period(telemetry_ref, _envelope(asset_id), rated_energy_mwh=100.0)
        assert summary.estimated_capacity_fade_pct > summary_ref.estimated_capacity_fade_pct
