"""Add a made-up post under "Sample Business" and print its approve link. Nothing is sent or published."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.approvals import approval_link, request_approval
from app.database import SessionLocal
from app.models import (
    AssetKind,
    BrandProfile,
    Business,
    GeneratedAsset,
    Post,
    PostStatus,
    PostType,
)
from app.schemas import BusinessCreate

CAPTION = "A brighter smile starts with small habits.\n\nBrush twice a day and book your check-up.\n\n#Sample #Smile"

with SessionLocal() as db:
    business = db.scalar(select(Business).where(Business.name == "Sample Business"))
    if business is None:
        data = BusinessCreate(name="Sample Business", industry="dental")
        business = Business(
            **data.model_dump(exclude={"brand_profile"}),
            brand_profile=BrandProfile(**data.brand_profile.model_dump()),
        )
    slides = [
        GeneratedAsset(kind=AssetKind.SLIDE, position=n, file_url=f"https://picsum.photos/id/{photo}/1080/1350.jpg")
        for n, photo in enumerate([1015, 1025, 1039], start=1)
    ]
    captions = [
        GeneratedAsset(kind=kind, text=CAPTION) for kind in (AssetKind.INSTAGRAM_CAPTION, AssetKind.FACEBOOK_CAPTION)
    ]
    post = Post(
        business=business,
        topic="Sample: brighter smile",
        type=PostType.CAROUSEL,
        scheduled_at=datetime.now(UTC) + timedelta(days=7),
        status=PostStatus.PREPARED,
        assets=slides + captions,
    )
    db.add(post)
    db.commit()
    print(approval_link(request_approval(db, post.id)))
