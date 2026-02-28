# EnegeX — BESS Revenue & Performance Assurance Platform

Vendor-agnostic software platform that continuously reconciles SCADA/EMS/BMS telemetry, market awards, revenue-grade metering, and settlement statements for battery energy storage systems (BESS).

## Problem

Battery owners/operators with multi-vendor fleets in liberalised markets lose material annual value because they cannot reconcile operational truth (SoC/SoH/availability, metered energy) with market outcomes (awards, dispatch, settlement statements) and contractual constraints (warranties, availability guarantees, capacity obligations).

Evidenced pain points:
- CAISO 2022: battery revenue ranged **$40–$239/kW-year** (6× spread); ~$8.4M in bid cost recovery later rescinded via tariff revision
- ERCOT 2023: best performer earned ~$118k/MW-year more than average
- NYSERDA: SoC data present for only 9 of 42 sites; operating temperature not tracked → degradation models are severely under-constrained
- EPRI: battery storage data is non-uniform and inconsistent across reporting entities

## Architecture

```
src/energex/
├── core/
│   ├── models.py          # Domain models: BESSAsset, TelemetryInterval, MarketAward,
│   │                      #   SettlementLineItem, WarrantyEnvelope, ...
│   └── config.py          # Environment-variable configuration
├── telemetry/
│   ├── normalizer.py      # Normalisation engine: raw → NormalisedTelemetry + QualityReport
│   ├── quality.py         # Quality engine: gap detection, frozen signals, SCADA vs meter
│   └── connectors/
│       ├── base.py        # Abstract connector interface
│       └── csv_import.py  # CSV/historian import connector
├── settlement/
│   ├── reconciler.py      # Dispatch-to-settlement reconciliation with variance attribution
│   └── parsers/
│       ├── base.py        # Abstract parser interface
│       └── caiso.py       # CAISO charge code mapping and statement parser
├── warranty/
│   └── guardrails.py      # Per-interval warranty checks + degradation summary
├── reporting/
│   └── reporter.py        # Unified assurance report (JSON-serialisable)
└── api/
    ├── main.py            # FastAPI application
    └── routes/
        ├── assets.py      # Asset CRUD
        ├── telemetry.py   # Telemetry ingestion + quality
        ├── settlement.py  # Settlement reconciliation
        └── warranty.py    # Warranty / degradation checks
```

## Core Modules

### 1. Telemetry Normalisation & Quality Engine

Ingests raw telemetry from any connector and produces a `NormalisedTelemetry` + `QualityReport`.

Quality checks:
- **Gap detection** — missing intervals in the expected time series
- **Missing signals** — SoC and temperature flagged individually (NYSERDA benchmark)
- **Frozen data** — N consecutive identical readings → likely stuck sensor
- **SoC jumps** — implausible state-of-charge changes between intervals
- **SCADA vs meter inconsistency** — flags when revenue-grade metering diverges from SCADA by >2%

### 2. Settlement Reconciliation Engine

Matches market awards against ISO settlement statement line items and produces a `ReconciliationReport` with:
- Per-interval variances with attributed root cause (`CLAWBACK`, `METERING`, `DISPATCH_CONSTRAINT`, `MARKET_RULE_CHANGE`, `TELEMETRY_GAP`)
- Clawback/rescind tracking (e.g. CAISO BCR rescinds)
- Data-confidence weighting of variance estimates

Currently supported markets: **CAISO** (extensible via `BaseSettlementParser`)

### 3. Warranty & Degradation Guardrails

Per-interval `WarrantyCheck` and period `DegradationSummary`:
- SoC window enforcement with configurable warning margins
- Thermal limit enforcement (charge/discharge/operating temperature)
- Simplified Arrhenius-influenced capacity fade model
- Explicit `DataConfidence` degradation when SoC or temperature is absent (per NYSERDA finding)

### 4. Reporting Engine

Assembles all module outputs into a single audit-ready JSON report with:
- Data quality summary (coverage %, gap count, findings)
- Settlement reconciliation summary (expected vs settled, clawbacks, top variances)
- Warranty/degradation summary
- Actionable flags (`ALERT`, `WARNING`, `INFO`)

## Quick Start

```bash
pip install -e ".[dev]"

# Run tests
pytest

# Start the API
uvicorn energex.api.main:app --reload
# Docs at http://localhost:8000/docs
```

## Configuration

Set environment variables with `ENERGEX_` prefix (or create a `.env` file):

| Variable | Default | Description |
|---|---|---|
| `ENERGEX_DATABASE_URL` | `sqlite:///./energex.db` | SQLAlchemy database URL |
| `ENERGEX_API_PORT` | `8000` | API listen port |
| `ENERGEX_MIN_HIGH_CONFIDENCE_FRACTION` | `0.90` | Min fraction of HIGH-confidence intervals before period is flagged |
| `ENERGEX_SOC_WARNING_MARGIN_PCT` | `5.0` | SoC proximity to limit that triggers WARNING (%) |
| `ENERGEX_TEMP_WARNING_MARGIN_C` | `5.0` | Temperature proximity to limit that triggers WARNING (°C) |

## API Endpoints

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/v1/assets/` | Register a BESS asset |
| `GET` | `/api/v1/assets/` | List assets (filter by region/status) |
| `POST` | `/api/v1/telemetry/ingest` | Ingest + normalise + quality-check telemetry |
| `POST` | `/api/v1/settlement/reconcile` | Reconcile awards vs settlement statement |
| `POST` | `/api/v1/warranty/check` | Warranty + degradation check |
| `GET` | `/health` | Health check |

## Roadmap

- **Phase 1 (current):** Settlement-grade reconciliation + telemetry quality for CAISO
- **Phase 2:** Warranty/degradation guardrails with improved telemetry completeness requirements; ERCOT + PJM + GB market parsers
- **Phase 3:** Safety/insurance reporting layer; multi-region expansion (EU, India)
- **Phase 4:** Dispatch optimisation assist using reconciled truth dataset
