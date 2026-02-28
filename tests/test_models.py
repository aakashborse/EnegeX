"""Tests for core domain model validation."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from energex.core.models import BESSAsset, MarketRegion, SettlementVariance, ChargeCodeCategory


class TestBESSAsset:
    def test_valid_asset(self):
        a = BESSAsset(
            name="CAISO-BESS-01",
            region=MarketRegion.CAISO,
            rated_power_mw=100.0,
            rated_energy_mwh=400.0,
            rated_duration_h=4.0,
        )
        assert a.rated_power_mw == 100.0

    def test_inconsistent_duration_raises(self):
        with pytest.raises(ValidationError):
            BESSAsset(
                name="Bad",
                region=MarketRegion.CAISO,
                rated_power_mw=100.0,
                rated_energy_mwh=400.0,
                rated_duration_h=2.0,  # inconsistent: should be 4.0
            )

    def test_negative_power_raises(self):
        with pytest.raises(ValidationError):
            BESSAsset(
                name="Bad",
                region=MarketRegion.ERCOT,
                rated_power_mw=-10.0,
                rated_energy_mwh=40.0,
                rated_duration_h=4.0,
            )


class TestSettlementVariance:
    def test_variance_computed(self):
        v = SettlementVariance(
            asset_id=uuid4(),
            interval_start=datetime(2024, 1, 1, tzinfo=timezone.utc),
            interval_end=datetime(2024, 1, 1, 0, 5, tzinfo=timezone.utc),
            category=ChargeCodeCategory.ENERGY,
            expected_revenue=1000.0,
            settled_revenue=900.0,
            variance=0.0,  # will be overwritten by validator
        )
        assert v.variance == pytest.approx(-100.0)
