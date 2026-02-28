"""Tests for settlement reconciliation engine and CAISO parser."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from energex.core.models import ChargeCodeCategory, VarianceSource
from energex.settlement.parsers.caiso import CaisoSettlementParser
from energex.settlement.reconciler import SettlementReconciler

BASE = datetime(2024, 1, 1, 8, 0, tzinfo=timezone.utc)


def _award_row(category="RTM_ENERGY", mw=10.0, price=50.0, offset_h=0):
    from datetime import timedelta
    start = BASE + timedelta(hours=offset_h)
    end = start + timedelta(minutes=5)
    return {
        "interval_start": start.isoformat(),
        "interval_end": end.isoformat(),
        "charge_code": category,
        "awarded_mw": mw,
        "price_per_mwh": price,
    }


def _statement_row(category="RTM_ENERGY", mwh=0.833, price=50.0, revenue=41.67,
                   statement_id="S1", version=1, is_clawback=False, offset_h=0):
    from datetime import timedelta
    start = BASE + timedelta(hours=offset_h)
    end = start + timedelta(minutes=5)
    return {
        "interval_start": start.isoformat(),
        "interval_end": end.isoformat(),
        "charge_code": category,
        "settled_mwh": mwh,
        "price_per_mwh": price,
        "settled_revenue": revenue,
        "statement_id": statement_id,
        "statement_version": version,
        "is_clawback": is_clawback,
    }


class TestCaisoParser:
    def test_award_maps_energy_code(self):
        parser = CaisoSettlementParser()
        asset_id = uuid4()
        awards = parser.parse_awards([_award_row("DAM_ENERGY")], asset_id)
        assert awards[0].category == ChargeCodeCategory.ENERGY

    def test_award_maps_bcr(self):
        parser = CaisoSettlementParser()
        asset_id = uuid4()
        awards = parser.parse_awards([_award_row("BCR_UP")], asset_id)
        assert awards[0].category == ChargeCodeCategory.BID_COST_RECOVERY

    def test_award_expected_revenue_computed(self):
        parser = CaisoSettlementParser()
        asset_id = uuid4()
        # 10 MW * $50/MWh * (5/60 h) = $41.67
        awards = parser.parse_awards([_award_row("RTM_ENERGY", mw=10.0, price=50.0)], asset_id)
        assert awards[0].expected_revenue == pytest.approx(10.0 * 50.0 * (5 / 60), rel=1e-3)

    def test_statement_clawback_is_negative(self):
        parser = CaisoSettlementParser()
        asset_id = uuid4()
        items = parser.parse_statement(
            [_statement_row(revenue=100.0, is_clawback=True)], asset_id
        )
        assert items[0].settled_revenue < 0

    def test_statement_unknown_charge_code(self):
        parser = CaisoSettlementParser()
        asset_id = uuid4()
        items = parser.parse_statement([_statement_row(category="UNKNOWN_XYZ")], asset_id)
        assert items[0].category == ChargeCodeCategory.OTHER


class TestSettlementReconciler:
    def _make_base_data(self, asset_id):
        parser = CaisoSettlementParser()
        awards = parser.parse_awards([_award_row(mw=10.0, price=50.0)], asset_id)
        # Perfect settlement: settled == expected
        items = parser.parse_statement(
            [_statement_row(mwh=10.0 * 5 / 60, price=50.0, revenue=awards[0].expected_revenue)],
            asset_id,
        )
        return awards, items

    def test_zero_variance_perfect_settlement(self):
        asset_id = uuid4()
        reconciler = SettlementReconciler()
        awards, items = self._make_base_data(asset_id)
        from datetime import timedelta
        report = reconciler.reconcile(
            asset_id=asset_id,
            period_start=BASE,
            period_end=BASE + timedelta(hours=1),
            awards=awards,
            line_items=items,
        )
        assert abs(report.total_variance) < 0.01

    def test_shortfall_produces_negative_variance(self):
        asset_id = uuid4()
        reconciler = SettlementReconciler()
        parser = CaisoSettlementParser()
        awards = parser.parse_awards([_award_row(mw=10.0, price=50.0)], asset_id)
        # Settled only 80% of expected
        items = parser.parse_statement(
            [_statement_row(revenue=awards[0].expected_revenue * 0.8)], asset_id
        )
        from datetime import timedelta
        report = reconciler.reconcile(
            asset_id=asset_id,
            period_start=BASE,
            period_end=BASE + timedelta(hours=1),
            awards=awards,
            line_items=items,
        )
        assert report.total_variance < 0

    def test_clawback_detected(self):
        asset_id = uuid4()
        reconciler = SettlementReconciler()
        parser = CaisoSettlementParser()
        # No awards; only a clawback statement (resettlement v2)
        clawback = _statement_row(revenue=-8_400_000.0, is_clawback=True, version=2, statement_id="S2")
        from datetime import timedelta
        items = parser.parse_statement([clawback], asset_id)
        report = reconciler.reconcile(
            asset_id=asset_id,
            period_start=BASE,
            period_end=BASE + timedelta(hours=1),
            awards=[],
            line_items=items,
        )
        assert report.total_clawback < 0

    def test_unmatched_award_creates_variance(self):
        asset_id = uuid4()
        reconciler = SettlementReconciler()
        parser = CaisoSettlementParser()
        awards = parser.parse_awards([_award_row(mw=5.0, price=100.0)], asset_id)
        from datetime import timedelta
        report = reconciler.reconcile(
            asset_id=asset_id,
            period_start=BASE,
            period_end=BASE + timedelta(hours=1),
            awards=awards,
            line_items=[],  # no statement items
        )
        # Missing settlement for awarded energy → negative variance
        assert report.total_variance < 0
        assert any("no matching settlement" in (v.notes or "").lower() for v in report.variances)

    def test_clawback_attributed_correctly(self):
        asset_id = uuid4()
        reconciler = SettlementReconciler()
        parser = CaisoSettlementParser()
        clawback_row = _statement_row(
            revenue=-500.0, is_clawback=True, version=2, statement_id="S_RESCIND"
        )
        from datetime import timedelta
        items = parser.parse_statement([clawback_row], asset_id)
        report = reconciler.reconcile(
            asset_id=asset_id,
            period_start=BASE,
            period_end=BASE + timedelta(hours=1),
            awards=[],
            line_items=items,
        )
        assert report.variances[0].attributed_source == VarianceSource.CLAWBACK
