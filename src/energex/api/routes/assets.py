"""Asset management endpoints."""

from __future__ import annotations

from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, status

from energex.core.models import AssetStatus, BESSAsset, MarketRegion

router = APIRouter(prefix="/assets", tags=["Assets"])

# In-memory store for MVP; replace with DB-backed repository in production
_asset_store: dict[UUID, BESSAsset] = {}


@router.post("/", response_model=BESSAsset, status_code=status.HTTP_201_CREATED)
async def create_asset(asset: BESSAsset) -> BESSAsset:
    """Register a new BESS asset."""
    if asset.id in _asset_store:
        raise HTTPException(status_code=409, detail=f"Asset {asset.id} already exists.")
    _asset_store[asset.id] = asset
    return asset


@router.get("/", response_model=list[BESSAsset])
async def list_assets(region: MarketRegion | None = None, status: AssetStatus | None = None) -> list[BESSAsset]:
    """List all registered assets, with optional filtering."""
    assets = list(_asset_store.values())
    if region:
        assets = [a for a in assets if a.region == region]
    if status:
        assets = [a for a in assets if a.status == status]
    return assets


@router.get("/{asset_id}", response_model=BESSAsset)
async def get_asset(asset_id: UUID) -> BESSAsset:
    """Get a specific asset by ID."""
    asset = _asset_store.get(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found.")
    return asset


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(asset_id: UUID) -> None:
    """Remove an asset registration."""
    if asset_id not in _asset_store:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found.")
    del _asset_store[asset_id]
