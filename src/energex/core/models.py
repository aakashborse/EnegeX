"""
Core domain models for the EnegeX BESS Revenue & Performance Assurance Platform.

Covers: assets, telemetry intervals, settlement records, warranty envelopes,
and data-quality metadata.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, model_validator


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class MarketRegion(str, Enum):
    CAISO = "CAISO"
    ERCOT = "ERCOT"
    PJM = "PJM"
    MISO = "MISO"
    NYISO = "NYISO"
    GB = "GB"       # Great Britain
    NEM = "NEM"     # Australia NEM
    EU = "EU"       # Generic EU / ENTSO-E
    OTHER = "OTHER"


class AssetStatus(str, Enum):
    COMMISSIONING = "COMMISSIONING"
    OPERATIONAL = "OPERATIONAL"
    DERATED = "DERATED"
    OFFLINE = "OFFLINE"
    DECOMMISSIONED = "DECOMMISSIONED"


class DataConfidence(str, Enum):
    """Per-interval data quality flag."""
    HIGH = "HIGH"       # All required signals present and plausible
    MEDIUM = "MEDIUM"   # Minor gaps or implausible values, interpolated
    LOW = "LOW"         # Critical signals missing or clearly erroneous
    ABSENT = "ABSENT"   # No data received for interval


class ChargeCodeCategory(str, Enum):
    """High-level settlement charge code categories."""
    ENERGY = "ENERGY"
    REGULATION_UP = "REGULATION_UP"
    REGULATION_DOWN = "REGULATION_DOWN"
    SPINNING_RESERVE = "SPINNING_RESERVE"
    NON_SPINNING_RESERVE = "NON_SPINNING_RESERVE"
    CAPACITY = "CAPACITY"
    BID_COST_RECOVERY = "BID_COST_RECOVERY"
    CONGESTION = "CONGESTION"
    TRANSMISSION = "TRANSMISSION"
    OTHER = "OTHER"


class VarianceSource(str, Enum):
    """Attributed root cause of a settlement variance."""
    METERING = "METERING"
    DISPATCH_CONSTRAINT = "DISPATCH_CONSTRAINT"
    MARKET_RULE_CHANGE = "MARKET_RULE_CHANGE"
    TELEMETRY_GAP = "TELEMETRY_GAP"
    CLAWBACK = "CLAWBACK"
    UNKNOWN = "UNKNOWN"


class WarrantyBreachSeverity(str, Enum):
    OK = "OK"
    WARNING = "WARNING"   # Approaching limit
    BREACH = "BREACH"     # Limit exceeded


# ---------------------------------------------------------------------------
# Asset
# ---------------------------------------------------------------------------


class BESSAsset(BaseModel):
    """A single battery energy storage system (site-level or unit-level)."""

    id: UUID = Field(default_factory=uuid4)
    name: str
    region: MarketRegion
    status: AssetStatus = AssetStatus.OPERATIONAL

    # Physical capacity
    rated_power_mw: float = Field(gt=0, description="Nameplate power rating (MW)")
    rated_energy_mwh: float = Field(gt=0, description="Nameplate energy capacity (MWh)")
    rated_duration_h: float = Field(gt=0, description="Rated duration at nameplate power (h)")

    # Metadata
    vendor: Optional[str] = None
    commissioning_date: Optional[datetime] = None
    owner: Optional[str] = None

    @model_validator(mode="after")
    def check_duration_consistent(self) -> "BESSAsset":
        expected = self.rated_energy_mwh / self.rated_power_mw
        if abs(expected - self.rated_duration_h) > 0.1:
            raise ValueError(
                f"rated_duration_h {self.rated_duration_h} is inconsistent with "
                f"rated_energy_mwh / rated_power_mw = {expected:.2f}"
            )
        return self


# ---------------------------------------------------------------------------
# Telemetry
# ---------------------------------------------------------------------------


class TelemetryInterval(BaseModel):
    """
    A single measurement interval from site SCADA/EMS/BMS.

    All power/energy signals follow the generator sign convention:
    positive = discharging (injecting to grid), negative = charging.
    """

    asset_id: UUID
    interval_start: datetime
    interval_end: datetime

    # Primary operational signals
    power_mw: Optional[float] = Field(default=None, description="Net AC power (MW)")
    energy_mwh: Optional[float] = Field(default=None, description="Net AC energy (MWh)")

    # State of charge (critical for degradation and warranty)
    soc_pct: Optional[float] = Field(default=None, ge=0, le=100, description="State of charge (%)")

    # Thermal / health signals
    avg_cell_temp_c: Optional[float] = Field(default=None, description="Average cell temperature (°C)")
    max_cell_temp_c: Optional[float] = Field(default=None, description="Max cell temperature (°C)")

    # Availability
    available: Optional[bool] = Field(default=None, description="Asset flagged as available")

    # Metering (revenue-grade, may differ from SCADA)
    metered_energy_mwh: Optional[float] = Field(
        default=None, description="Revenue-grade metered energy (MWh)"
    )

    # Data quality
    confidence: DataConfidence = DataConfidence.HIGH
    missing_signals: list[str] = Field(default_factory=list)

    @property
    def interval_duration_h(self) -> float:
        return (self.interval_end - self.interval_start).total_seconds() / 3600


class NormalisedTelemetry(BaseModel):
    """Batch output from the telemetry normalisation engine."""

    asset_id: UUID
    period_start: datetime
    period_end: datetime
    intervals: list[TelemetryInterval]

    total_discharge_mwh: float = 0.0
    total_charge_mwh: float = 0.0
    avg_soc_pct: Optional[float] = None
    availability_pct: Optional[float] = None
    data_confidence_summary: dict[DataConfidence, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Settlement
# ---------------------------------------------------------------------------


class MarketAward(BaseModel):
    """A single market award from the ISO/RTO dispatch engine."""

    asset_id: UUID
    interval_start: datetime
    interval_end: datetime
    category: ChargeCodeCategory
    awarded_mw: float
    awarded_price_per_mwh: float
    expected_revenue: float = Field(
        default=0.0, description="Calculated at award time: awarded_mw * price * duration_h"
    )

    @model_validator(mode="after")
    def compute_expected_revenue(self) -> "MarketAward":
        if self.expected_revenue == 0.0:
            duration_h = (self.interval_end - self.interval_start).total_seconds() / 3600
            self.expected_revenue = self.awarded_mw * self.awarded_price_per_mwh * duration_h
        return self


class SettlementLineItem(BaseModel):
    """One line item from an ISO/RTO settlement statement."""

    asset_id: UUID
    statement_id: str
    statement_version: int = 1          # increments with resettlements/true-ups
    interval_start: datetime
    interval_end: datetime
    category: ChargeCodeCategory
    charge_code: str                    # Market-specific code (e.g. "BCR_UP")
    settled_mwh: float
    settlement_price_per_mwh: float
    settled_revenue: float

    is_clawback: bool = False           # True when this line reverses a prior payment


class SettlementVariance(BaseModel):
    """Variance between expected revenue (from awards/telemetry) and settled revenue."""

    asset_id: UUID
    interval_start: datetime
    interval_end: datetime
    category: ChargeCodeCategory
    expected_revenue: float
    settled_revenue: float
    variance: float                    # settled - expected (negative = shortfall)
    attributed_source: VarianceSource = VarianceSource.UNKNOWN
    confidence: DataConfidence = DataConfidence.HIGH
    notes: Optional[str] = None

    @model_validator(mode="after")
    def compute_variance(self) -> "SettlementVariance":
        self.variance = self.settled_revenue - self.expected_revenue
        return self


class ReconciliationReport(BaseModel):
    """Full reconciliation output for an asset over a settlement period."""

    asset_id: UUID
    period_start: datetime
    period_end: datetime
    statement_ids: list[str]

    total_expected_revenue: float
    total_settled_revenue: float
    total_variance: float
    total_clawback: float

    variances: list[SettlementVariance]
    high_confidence_variance_pct: Optional[float] = None  # Fraction of variance with HIGH confidence

    @model_validator(mode="after")
    def compute_totals(self) -> "ReconciliationReport":
        self.total_variance = self.total_settled_revenue - self.total_expected_revenue
        self.total_clawback = sum(
            v.settled_revenue for v in self.variances if v.settled_revenue < 0
        )
        n_high = sum(1 for v in self.variances if v.confidence == DataConfidence.HIGH)
        if self.variances:
            self.high_confidence_variance_pct = n_high / len(self.variances)
        return self


# ---------------------------------------------------------------------------
# Warranty & Degradation
# ---------------------------------------------------------------------------


class WarrantyEnvelope(BaseModel):
    """
    Contractual operating constraints that define the warranty boundary.

    Exceeding these parameters risks voiding OEM warranty or triggering
    augmentation/capacity-guarantee obligations.
    """

    asset_id: UUID
    vendor: str

    # Throughput-based limits
    max_annual_throughput_mwh: Optional[float] = None
    max_lifetime_throughput_mwh: Optional[float] = None

    # SoC window
    min_soc_pct: float = Field(default=0.0, ge=0, le=100)
    max_soc_pct: float = Field(default=100.0, ge=0, le=100)

    # Thermal limits
    max_charge_temp_c: Optional[float] = None
    max_discharge_temp_c: Optional[float] = None
    min_operating_temp_c: Optional[float] = None

    # Availability guarantee
    min_availability_pct: Optional[float] = Field(default=None, ge=0, le=100)

    # Warranty period
    warranty_start: datetime
    warranty_end: datetime


class WarrantyCheck(BaseModel):
    """Result of checking a telemetry interval against its warranty envelope."""

    asset_id: UUID
    interval_start: datetime
    interval_end: datetime
    severity: WarrantyBreachSeverity = WarrantyBreachSeverity.OK
    violations: list[str] = Field(default_factory=list)  # Human-readable breach descriptions
    lifecycle_cost_indicator: Optional[float] = Field(
        default=None,
        description=(
            "Estimated incremental lifecycle cost of this interval's operation ($/MWh cycled)."
            " None when inputs are insufficient."
        ),
    )


class DegradationSummary(BaseModel):
    """Aggregated degradation indicators for a reporting period."""

    asset_id: UUID
    period_start: datetime
    period_end: datetime

    throughput_mwh: float
    throughput_utilisation_pct: Optional[float] = None   # vs annual warranty limit
    soc_violations: int = 0
    thermal_violations: int = 0
    estimated_capacity_fade_pct: Optional[float] = Field(
        default=None,
        description=(
            "Model-estimated capacity fade over period. "
            "None when SoC/temperature data is insufficient (per NYSERDA finding)."
        ),
    )
    data_sufficiency: DataConfidence = DataConfidence.HIGH
