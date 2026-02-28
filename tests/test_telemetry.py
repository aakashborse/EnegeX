"""Tests for the telemetry normalisation and quality engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from energex.core.models import DataConfidence, TelemetryInterval
from energex.telemetry.normalizer import TelemetryNormaliser
from energex.telemetry.quality import TelemetryQualityEngine


def _make_interval(
    start: datetime,
    minutes: int = 5,
    power_mw: float | None = 10.0,
    energy_mwh: float | None = None,
    soc_pct: float | None = 50.0,
    avg_cell_temp_c: float | None = 25.0,
    metered_energy_mwh: float | None = None,
    available: bool | None = True,
    asset_id=None,
) -> TelemetryInterval:
    if asset_id is None:
        asset_id = uuid4()
    end = start + timedelta(minutes=minutes)
    if energy_mwh is None and power_mw is not None:
        energy_mwh = power_mw * (minutes / 60)
    return TelemetryInterval(
        asset_id=asset_id,
        interval_start=start,
        interval_end=end,
        power_mw=power_mw,
        energy_mwh=energy_mwh,
        soc_pct=soc_pct,
        avg_cell_temp_c=avg_cell_temp_c,
        metered_energy_mwh=metered_energy_mwh,
        available=available,
    )


BASE = datetime(2024, 1, 1, tzinfo=timezone.utc)


class TestTelemetryNormaliser:
    def test_discharge_accumulates(self):
        asset_id = uuid4()
        intervals = [
            _make_interval(BASE + timedelta(minutes=i * 5), energy_mwh=0.5, asset_id=asset_id)
            for i in range(4)
        ]
        normaliser = TelemetryNormaliser()
        result, _ = normaliser.normalise(asset_id, intervals)
        assert abs(result.total_discharge_mwh - 2.0) < 1e-9

    def test_charge_accumulates_negative(self):
        asset_id = uuid4()
        intervals = [
            _make_interval(BASE + timedelta(minutes=i * 5), energy_mwh=-0.5, asset_id=asset_id)
            for i in range(4)
        ]
        normaliser = TelemetryNormaliser()
        result, _ = normaliser.normalise(asset_id, intervals)
        assert result.total_discharge_mwh == 0.0
        assert abs(result.total_charge_mwh - (-2.0)) < 1e-9

    def test_availability_computed(self):
        asset_id = uuid4()
        intervals = [
            _make_interval(BASE + timedelta(minutes=i * 5), available=(i % 4 != 0), asset_id=asset_id)
            for i in range(4)
        ]
        normaliser = TelemetryNormaliser()
        result, _ = normaliser.normalise(asset_id, intervals)
        assert result.availability_pct == pytest.approx(75.0)

    def test_avg_soc_computed(self):
        asset_id = uuid4()
        soc_values = [40.0, 50.0, 60.0, 70.0]
        intervals = [
            _make_interval(BASE + timedelta(minutes=i * 5), soc_pct=soc_values[i], asset_id=asset_id)
            for i in range(4)
        ]
        normaliser = TelemetryNormaliser()
        result, _ = normaliser.normalise(asset_id, intervals)
        assert result.avg_soc_pct == pytest.approx(55.0)

    def test_empty_returns_zero_totals(self):
        asset_id = uuid4()
        normaliser = TelemetryNormaliser()
        result, quality = normaliser.normalise(asset_id, [])
        assert result.total_discharge_mwh == 0.0
        assert quality.total_intervals == 0


class TestTelemetryQualityEngine:
    def test_gap_detection(self):
        asset_id = uuid4()
        engine = TelemetryQualityEngine(expected_resolution_minutes=5)
        intervals = [
            _make_interval(BASE, asset_id=asset_id),
            # 30-minute gap here
            _make_interval(BASE + timedelta(minutes=35), asset_id=asset_id),
        ]
        report = engine.analyse(asset_id, intervals)
        assert len(report.gap_intervals) >= 1

    def test_missing_soc_flagged(self):
        asset_id = uuid4()
        engine = TelemetryQualityEngine()
        intervals = [
            _make_interval(BASE + timedelta(minutes=i * 5), soc_pct=None, asset_id=asset_id)
            for i in range(3)
        ]
        report = engine.analyse(asset_id, intervals)
        soc_findings = [f for f in report.findings if f.signal == "soc_pct" and f.finding_type == "MISSING"]
        assert len(soc_findings) == 3

    def test_missing_temperature_flagged(self):
        asset_id = uuid4()
        engine = TelemetryQualityEngine()
        intervals = [
            _make_interval(BASE + timedelta(minutes=i * 5), avg_cell_temp_c=None, asset_id=asset_id)
            for i in range(2)
        ]
        report = engine.analyse(asset_id, intervals)
        temp_findings = [f for f in report.findings if f.signal == "avg_cell_temp_c"]
        assert len(temp_findings) == 2

    def test_metering_inconsistency_flagged(self):
        asset_id = uuid4()
        engine = TelemetryQualityEngine()
        # SCADA says 1.0 MWh; meter says 1.05 MWh (5% discrepancy > 2% threshold)
        interval = _make_interval(BASE, energy_mwh=1.0, metered_energy_mwh=1.05, asset_id=asset_id)
        report = engine.analyse(asset_id, [interval])
        inconsistent = [f for f in report.findings if f.finding_type == "INCONSISTENT"]
        assert len(inconsistent) == 1

    def test_frozen_soc_flagged(self):
        asset_id = uuid4()
        engine = TelemetryQualityEngine()
        # 8 consecutive identical SoC values → frozen signal
        intervals = [
            _make_interval(BASE + timedelta(minutes=i * 5), soc_pct=50.0, asset_id=asset_id)
            for i in range(8)
        ]
        report = engine.analyse(asset_id, intervals)
        frozen = [f for f in report.findings if f.finding_type == "FROZEN" and f.signal == "soc_pct"]
        assert len(frozen) == 1

    def test_soc_jump_flagged(self):
        asset_id = uuid4()
        engine = TelemetryQualityEngine()
        intervals = [
            _make_interval(BASE, soc_pct=20.0, asset_id=asset_id),
            _make_interval(BASE + timedelta(minutes=5), soc_pct=80.0, asset_id=asset_id),
        ]
        report = engine.analyse(asset_id, intervals)
        jumps = [f for f in report.findings if f.finding_type == "OUT_OF_RANGE" and f.signal == "soc_pct"]
        assert len(jumps) == 1

    def test_high_confidence_pct_perfect_data(self):
        asset_id = uuid4()
        engine = TelemetryQualityEngine()
        intervals = [
            _make_interval(BASE + timedelta(minutes=i * 5), asset_id=asset_id)
            for i in range(10)
        ]
        report = engine.analyse(asset_id, intervals)
        assert report.high_confidence_pct == 100.0
