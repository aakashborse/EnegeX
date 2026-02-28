"""
Reporting engine.

Produces structured summary dicts suitable for export to JSON, PDF, or
lender/investor reporting dashboards.  All monetary figures are in USD.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from energex.core.models import (
    BESSAsset,
    DataConfidence,
    DegradationSummary,
    ReconciliationReport,
    WarrantyBreachSeverity,
    WarrantyCheck,
)
from energex.telemetry.quality import QualityReport


class ReportingEngine:
    """
    Assembles cross-module outputs into a unified assurance report.

    The report format is deliberately flat and JSON-serialisable so it can
    be consumed by downstream dashboards, lender reporting portals, and
    audit workflows.
    """

    def assurance_report(
        self,
        asset: BESSAsset,
        period_start: datetime,
        period_end: datetime,
        quality_report: QualityReport,
        reconciliation_report: ReconciliationReport,
        degradation_summary: DegradationSummary,
        warranty_checks: list[WarrantyCheck],
    ) -> dict[str, Any]:
        n_breaches = sum(1 for c in warranty_checks if c.severity == WarrantyBreachSeverity.BREACH)
        n_warnings = sum(1 for c in warranty_checks if c.severity == WarrantyBreachSeverity.WARNING)

        top_variances = sorted(
            reconciliation_report.variances,
            key=lambda v: abs(v.variance),
            reverse=True,
        )[:10]

        clawback_pct: float | None = None
        if abs(reconciliation_report.total_expected_revenue) > 1e-6:
            clawback_pct = (
                abs(reconciliation_report.total_clawback)
                / abs(reconciliation_report.total_expected_revenue)
                * 100
            )

        return {
            "report_type": "BESS_ASSURANCE",
            "generated_at": datetime.utcnow().isoformat() + "Z",
            "asset": {
                "id": str(asset.id),
                "name": asset.name,
                "region": asset.region.value,
                "rated_power_mw": asset.rated_power_mw,
                "rated_energy_mwh": asset.rated_energy_mwh,
                "vendor": asset.vendor,
            },
            "period": {
                "start": period_start.isoformat(),
                "end": period_end.isoformat(),
            },
            "data_quality": {
                "total_intervals": quality_report.total_intervals,
                "high_confidence_pct": round(quality_report.high_confidence_pct, 2),
                "soc_coverage_pct": quality_report.soc_coverage_pct,
                "temperature_coverage_pct": quality_report.temperature_coverage_pct,
                "gap_count": len(quality_report.gap_intervals),
                "total_findings": len(quality_report.findings),
                "confidence_breakdown": {
                    k.value: v for k, v in quality_report.intervals_by_confidence.items()
                },
            },
            "settlement_reconciliation": {
                "statement_ids": reconciliation_report.statement_ids,
                "total_expected_revenue_usd": round(reconciliation_report.total_expected_revenue, 2),
                "total_settled_revenue_usd": round(reconciliation_report.total_settled_revenue, 2),
                "total_variance_usd": round(reconciliation_report.total_variance, 2),
                "total_clawback_usd": round(reconciliation_report.total_clawback, 2),
                "clawback_pct_of_expected": round(clawback_pct, 2) if clawback_pct else None,
                "high_confidence_variance_pct": (
                    round(reconciliation_report.high_confidence_variance_pct * 100, 1)
                    if reconciliation_report.high_confidence_variance_pct is not None
                    else None
                ),
                "variance_count": len(reconciliation_report.variances),
                "top_variances": [
                    {
                        "interval_start": v.interval_start.isoformat(),
                        "category": v.category.value,
                        "expected_usd": round(v.expected_revenue, 2),
                        "settled_usd": round(v.settled_revenue, 2),
                        "variance_usd": round(v.variance, 2),
                        "attributed_to": v.attributed_source.value,
                        "confidence": v.confidence.value,
                        "notes": v.notes,
                    }
                    for v in top_variances
                ],
            },
            "warranty_and_degradation": {
                "warranty_breach_intervals": n_breaches,
                "warranty_warning_intervals": n_warnings,
                "throughput_mwh": degradation_summary.throughput_mwh,
                "throughput_utilisation_pct": degradation_summary.throughput_utilisation_pct,
                "soc_violations": degradation_summary.soc_violations,
                "thermal_violations": degradation_summary.thermal_violations,
                "estimated_capacity_fade_pct": degradation_summary.estimated_capacity_fade_pct,
                "data_sufficiency": degradation_summary.data_sufficiency.value,
                "data_sufficiency_note": _data_sufficiency_note(degradation_summary.data_sufficiency),
            },
            "flags": _derive_flags(quality_report, reconciliation_report, degradation_summary, n_breaches),
        }


def _data_sufficiency_note(confidence: DataConfidence) -> str:
    notes = {
        DataConfidence.HIGH: "All required signals present; degradation estimate is reliable.",
        DataConfidence.MEDIUM: (
            "Temperature data absent; degradation estimate is throughput-only "
            "(thermal acceleration not modelled). Collect cell temperature to improve accuracy."
        ),
        DataConfidence.LOW: (
            "SoC data absent; degradation model cannot run. "
            "This reflects NYSERDA's finding that SoC was missing for 33 of 42 sites. "
            "Instrument SoC reporting to unlock degradation and warranty analytics."
        ),
        DataConfidence.ABSENT: "No telemetry data available for this period.",
    }
    return notes.get(confidence, "")


def _derive_flags(
    quality: QualityReport,
    recon: ReconciliationReport,
    degradation: DegradationSummary,
    n_warranty_breaches: int,
) -> list[dict[str, str]]:
    flags = []

    if quality.high_confidence_pct < 90:
        flags.append({
            "level": "WARNING",
            "code": "LOW_DATA_CONFIDENCE",
            "message": (
                f"Only {quality.high_confidence_pct:.1f}% of intervals have HIGH confidence. "
                "Settlement reconciliation accuracy is reduced."
            ),
        })

    if quality.soc_coverage_pct is not None and quality.soc_coverage_pct < 95:
        flags.append({
            "level": "WARNING",
            "code": "INSUFFICIENT_SOC_DATA",
            "message": (
                f"SoC data present for only {quality.soc_coverage_pct:.1f}% of intervals. "
                "Degradation modelling and warranty compliance cannot be fully assessed."
            ),
        })

    if abs(recon.total_clawback) > 0:
        flags.append({
            "level": "INFO",
            "code": "CLAWBACK_DETECTED",
            "message": (
                f"Settlement clawback of ${abs(recon.total_clawback):,.2f} detected. "
                "Review statement versions for tariff changes or rescinds."
            ),
        })

    large_variance_threshold = abs(recon.total_expected_revenue) * 0.05
    if abs(recon.total_variance) > large_variance_threshold and abs(recon.total_expected_revenue) > 0:
        flags.append({
            "level": "ALERT",
            "code": "LARGE_SETTLEMENT_VARIANCE",
            "message": (
                f"Total settlement variance ${recon.total_variance:,.2f} exceeds 5% of expected revenue. "
                "Investigate metering, dispatch constraints, or market rule changes."
            ),
        })

    if n_warranty_breaches > 0:
        flags.append({
            "level": "ALERT",
            "code": "WARRANTY_BREACH",
            "message": (
                f"{n_warranty_breaches} interval(s) operated outside the warranty envelope. "
                "Review SoC limits and temperature constraints with OEM."
            ),
        })

    return flags
