"""Abstract base class for SCADA/EMS/BMS data source connectors."""

from __future__ import annotations

import abc
from datetime import datetime
from uuid import UUID

from energex.core.models import TelemetryInterval


class BaseConnector(abc.ABC):
    """
    Protocol-agnostic interface for pulling raw telemetry from a data source.

    Concrete implementations exist for Modbus, DNP3, REST, CSV imports, etc.
    The normaliser consumes the raw output of `fetch_intervals` and applies
    quality checks and unit conversions regardless of the source protocol.
    """

    name: str  # Human-readable connector name (e.g. "SCADA-REST", "Modbus-TCP")

    @abc.abstractmethod
    async def fetch_intervals(
        self,
        asset_id: UUID,
        start: datetime,
        end: datetime,
        resolution_minutes: int = 5,
    ) -> list[TelemetryInterval]:
        """
        Retrieve raw telemetry intervals for an asset over [start, end).

        Implementations MUST:
        - Return intervals in chronological order.
        - Set `confidence = DataConfidence.ABSENT` for intervals with no data.
        - Populate `missing_signals` with the names of any expected signals
          that were not available in the source.
        - NOT raise on partial data; partial intervals are valid output.
        """

    @abc.abstractmethod
    async def health_check(self) -> bool:
        """Return True if the data source is reachable."""
