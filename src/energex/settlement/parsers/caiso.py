"""
CAISO settlement statement parser.

Maps CAISO charge codes to canonical ChargeCodeCategory values and parses
awards (from the day-ahead and real-time markets) and settlement statements
(including Bid Cost Recovery and true-ups).

Key CAISO context (from market monitoring evidence):
- Batteries received ~$30.5M in Bid Cost Recovery (BCR) in 2022; ~$8.4M of
  this was later rescinded due to a tariff revision (clawback).
- BCR payments were ~7% of total net battery revenues in 2023.
- Statement revisions (resettlement) can occur after several months; the parser
  tracks statement_version to support clawback attribution.

Input format expected (dict per award / per line item):
  Award dict keys:
    interval_start, interval_end, charge_code, awarded_mw, price_per_mwh

  Statement line item dict keys:
    statement_id, statement_version, interval_start, interval_end,
    charge_code, settled_mwh, price_per_mwh, settled_revenue, is_clawback
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from energex.core.models import (
    ChargeCodeCategory,
    MarketAward,
    SettlementLineItem,
)
from energex.settlement.parsers.base import BaseSettlementParser

# CAISO charge code → canonical category mapping.
# Incomplete by design: unmapped codes fall back to OTHER.
_CAISO_CODE_MAP: dict[str, ChargeCodeCategory] = {
    # Energy
    "DAM_ENERGY": ChargeCodeCategory.ENERGY,
    "RTM_ENERGY": ChargeCodeCategory.ENERGY,
    "IMBALANCE_ENERGY": ChargeCodeCategory.ENERGY,
    # Regulation
    "REG_UP": ChargeCodeCategory.REGULATION_UP,
    "REG_DOWN": ChargeCodeCategory.REGULATION_DOWN,
    # Reserves
    "SPIN_RES": ChargeCodeCategory.SPINNING_RESERVE,
    "NON_SPIN": ChargeCodeCategory.NON_SPINNING_RESERVE,
    # Bid Cost Recovery
    "BCR_UP": ChargeCodeCategory.BID_COST_RECOVERY,
    "BCR_DOWN": ChargeCodeCategory.BID_COST_RECOVERY,
    "BCR": ChargeCodeCategory.BID_COST_RECOVERY,
    # Congestion
    "CRR": ChargeCodeCategory.CONGESTION,
    "CONGEST": ChargeCodeCategory.CONGESTION,
    # Capacity
    "RA_CAP": ChargeCodeCategory.CAPACITY,
}


def _map_category(charge_code: str) -> ChargeCodeCategory:
    return _CAISO_CODE_MAP.get(charge_code.upper(), ChargeCodeCategory.OTHER)


def _parse_dt(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


class CaisoSettlementParser(BaseSettlementParser):
    market = "CAISO"

    def parse_awards(self, raw: dict | list, asset_id: UUID) -> list[MarketAward]:
        rows = raw if isinstance(raw, list) else [raw]
        awards: list[MarketAward] = []
        for row in rows:
            interval_start = _parse_dt(row["interval_start"])
            interval_end = _parse_dt(row["interval_end"])
            charge_code = str(row["charge_code"])
            awarded_mw = float(row["awarded_mw"])
            price = float(row["price_per_mwh"])

            duration_h = (interval_end - interval_start).total_seconds() / 3600
            expected_revenue = awarded_mw * price * duration_h

            awards.append(
                MarketAward(
                    asset_id=asset_id,
                    interval_start=interval_start,
                    interval_end=interval_end,
                    category=_map_category(charge_code),
                    awarded_mw=awarded_mw,
                    awarded_price_per_mwh=price,
                    expected_revenue=expected_revenue,
                )
            )
        return awards

    def parse_statement(self, raw: dict | list, asset_id: UUID) -> list[SettlementLineItem]:
        rows = raw if isinstance(raw, list) else [raw]
        items: list[SettlementLineItem] = []
        for row in rows:
            is_clawback = bool(row.get("is_clawback", False))
            settled_revenue = float(row["settled_revenue"])

            # Clawback lines should always be negative
            if is_clawback and settled_revenue > 0:
                settled_revenue = -settled_revenue

            items.append(
                SettlementLineItem(
                    asset_id=asset_id,
                    statement_id=str(row["statement_id"]),
                    statement_version=int(row.get("statement_version", 1)),
                    interval_start=_parse_dt(row["interval_start"]),
                    interval_end=_parse_dt(row["interval_end"]),
                    category=_map_category(str(row["charge_code"])),
                    charge_code=str(row["charge_code"]),
                    settled_mwh=float(row["settled_mwh"]),
                    settlement_price_per_mwh=float(row["price_per_mwh"]),
                    settled_revenue=settled_revenue,
                    is_clawback=is_clawback,
                )
            )
        return items
