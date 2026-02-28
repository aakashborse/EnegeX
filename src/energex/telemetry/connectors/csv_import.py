"""
CSV-based connector for bulk telemetry import.

Supports import from historian exports, SCADA CSV dumps, or test fixtures.
Expected CSV columns (all optional except interval_start):

  interval_start, interval_end, power_mw, energy_mwh, soc_pct,
  avg_cell_temp_c, max_cell_temp_c, available, metered_energy_mwh
"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta
from typing import Optional
from uuid import UUID

from energex.core.models import DataConfidence, TelemetryInterval
from energex.telemetry.connectors.base import BaseConnector

REQUIRED_SIGNALS = {"power_mw", "energy_mwh", "soc_pct", "avg_cell_temp_c"}
_BOOL_TRUE = {"true", "1", "yes"}


def _parse_optional_float(value: str) -> Optional[float]:
    v = value.strip()
    if not v or v.lower() in ("", "nan", "none", "null"):
        return None
    return float(v)


def _parse_optional_bool(value: str) -> Optional[bool]:
    v = value.strip().lower()
    if not v or v in ("", "nan", "none", "null"):
        return None
    return v in _BOOL_TRUE


class CsvConnector(BaseConnector):
    """
    Load telemetry from a CSV string or file path.

    Primarily used for testing, data ingestion pipelines, and one-off imports
    from historian exports.
    """

    name = "CSV-Import"

    def __init__(
        self,
        csv_content: Optional[str] = None,
        file_path: Optional[str] = None,
        default_resolution_minutes: int = 5,
    ) -> None:
        if csv_content is None and file_path is None:
            raise ValueError("Either csv_content or file_path must be provided.")
        self._csv_content = csv_content
        self._file_path = file_path
        self._default_resolution_minutes = default_resolution_minutes

    def _load_content(self) -> str:
        if self._csv_content:
            return self._csv_content
        with open(self._file_path, encoding="utf-8") as f:  # type: ignore[arg-type]
            return f.read()

    async def fetch_intervals(
        self,
        asset_id: UUID,
        start: datetime,
        end: datetime,
        resolution_minutes: int = 5,
    ) -> list[TelemetryInterval]:
        content = self._load_content()
        reader = csv.DictReader(io.StringIO(content))
        intervals: list[TelemetryInterval] = []

        for row in reader:
            interval_start = datetime.fromisoformat(row["interval_start"])
            if not (start <= interval_start < end):
                continue

            raw_end = row.get("interval_end", "").strip()
            interval_end = (
                datetime.fromisoformat(raw_end)
                if raw_end
                else interval_start + timedelta(minutes=resolution_minutes)
            )

            power_mw = _parse_optional_float(row.get("power_mw", ""))
            energy_mwh = _parse_optional_float(row.get("energy_mwh", ""))
            soc_pct = _parse_optional_float(row.get("soc_pct", ""))
            avg_cell_temp_c = _parse_optional_float(row.get("avg_cell_temp_c", ""))
            max_cell_temp_c = _parse_optional_float(row.get("max_cell_temp_c", ""))
            metered_energy_mwh = _parse_optional_float(row.get("metered_energy_mwh", ""))
            available = _parse_optional_bool(row.get("available", ""))

            missing = [
                sig
                for sig in REQUIRED_SIGNALS
                if locals()[sig] is None
            ]

            if len(missing) == len(REQUIRED_SIGNALS):
                confidence = DataConfidence.ABSENT
            elif missing:
                confidence = DataConfidence.LOW if "soc_pct" in missing else DataConfidence.MEDIUM
            else:
                confidence = DataConfidence.HIGH

            intervals.append(
                TelemetryInterval(
                    asset_id=asset_id,
                    interval_start=interval_start,
                    interval_end=interval_end,
                    power_mw=power_mw,
                    energy_mwh=energy_mwh,
                    soc_pct=soc_pct,
                    avg_cell_temp_c=avg_cell_temp_c,
                    max_cell_temp_c=max_cell_temp_c,
                    metered_energy_mwh=metered_energy_mwh,
                    available=available,
                    confidence=confidence,
                    missing_signals=missing,
                )
            )

        intervals.sort(key=lambda i: i.interval_start)
        return intervals

    async def health_check(self) -> bool:
        try:
            self._load_content()
            return True
        except Exception:
            return False
