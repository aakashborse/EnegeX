"""Abstract base class for ISO/RTO settlement statement parsers."""

from __future__ import annotations

import abc
from uuid import UUID

from energex.core.models import MarketAward, SettlementLineItem


class BaseSettlementParser(abc.ABC):
    """
    Parse market-specific settlement statement formats into canonical models.

    Each ISO/RTO has its own statement format, charge codes, and revision
    cadence.  Concrete parsers translate from raw statement data to the
    SettlementLineItem / MarketAward canonical models so the reconciler
    can work market-agnostically.
    """

    market: str  # e.g. "CAISO", "ERCOT"

    @abc.abstractmethod
    def parse_awards(self, raw: dict | list, asset_id: UUID) -> list[MarketAward]:
        """Parse market dispatch awards into canonical MarketAward objects."""

    @abc.abstractmethod
    def parse_statement(self, raw: dict | list, asset_id: UUID) -> list[SettlementLineItem]:
        """Parse a settlement statement into canonical SettlementLineItem objects."""
