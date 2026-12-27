"""Routes to create, list, read and update businesses and their brand profiles."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import BrandProfile, Business
from app.schemas import (
    BrandProfileRead,
    BrandProfileUpdate,
    BusinessCreate,
    BusinessRead,
    BusinessSummary,
    BusinessUpdate,
)

router = APIRouter(prefix="/businesses", tags=["businesses"])
Db = Annotated[Session, Depends(get_db)]


def get_business(business_id: int, db: Db) -> Business:
    """Like Django's get_object_or_404."""
    business = db.get(Business, business_id)
    if business is None:
        raise HTTPException(status_code=404, detail="Business not found")
    return business


CurrentBusiness = Annotated[Business, Depends(get_business)]


@router.post("", response_model=BusinessRead, status_code=201)
def create_business(data: BusinessCreate, db: Db):
    business = Business(
        **data.model_dump(exclude={"brand_profile"}),
        brand_profile=BrandProfile(**data.brand_profile.model_dump()),
    )
    db.add(business)
    db.commit()
    return business


@router.get("", response_model=list[BusinessSummary])
def list_businesses(
    db: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return db.scalars(select(Business).order_by(Business.id).limit(limit).offset(offset)).all()


@router.get("/{business_id}", response_model=BusinessRead)
def read_business(business: CurrentBusiness):
    return business


@router.patch("/{business_id}", response_model=BusinessRead)
def update_business(data: BusinessUpdate, business: CurrentBusiness, db: Db):
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(business, field, value)
    db.commit()
    return business


@router.patch("/{business_id}/brand-profile", response_model=BrandProfileRead)
def update_brand_profile(data: BrandProfileUpdate, business: CurrentBusiness, db: Db):
    """Only the fields you send change. Lists and dicts are replaced whole, not merged."""
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(business.brand_profile, field, value)
    db.commit()
    return business.brand_profile
