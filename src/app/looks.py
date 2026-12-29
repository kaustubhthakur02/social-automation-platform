"""Admin pages for how a client's slides and Reels look: logo, colours and music, with a sample slide. The login protects them."""

import io
import re
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.businesses import CurrentBusiness
from app.content import look_of
from app.database import get_db
from app.images import (
    MAX_UPLOAD_MB,
    ImageError,
    new_file,
    path_of,
    read_upload,
    store_logo,
)
from app.models import Business
from app.reels import ReelError, convert_music
from app.slides import DEFAULT_COLOURS, SlideError, draw_slide
from app.templating import templates

router = APIRouter(prefix="/clients", include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]

HEX_COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")
COLOURS = {
    "primary": "Main colour: the background when a slide has no photo",
    "dark": "Dark colour: the shade behind the text",
    "text": "Text colour",
    "accent": "Highlight colour: the line, the dots and the contact label",
}


@router.get("")
def list_clients(request: Request, db: Db):
    businesses = db.scalars(select(Business).order_by(Business.name, Business.id)).all()
    return templates.TemplateResponse(request, "client_list.html", {"businesses": businesses})


def show(request: Request, business: Business, message: str = "", status_code: int = 200):
    profile = business.brand_profile
    context = {
        "business": business,
        "logo": profile.logo if path_of(profile.logo) else None,
        "music": profile.music if path_of(profile.music) else None,
        "colours": [(name, label, profile.colours.get(name, DEFAULT_COLOURS[name])) for name, label in COLOURS.items()],
        "max_mb": MAX_UPLOAD_MB,
        "message": message,
        "changed": int(profile.updated_at.timestamp() * 1000),  # makes the browser load the sample again
    }
    return templates.TemplateResponse(request, "client_look.html", context, status_code=status_code)


@router.get("/{business_id}/look")
def look_page(request: Request, business: CurrentBusiness):
    return show(request, business)


@router.get("/{business_id}/sample.jpg")
def sample(business: CurrentBusiness):
    closing = business.brand_profile.closing_line
    try:
        slide = draw_slide("This is how a headline looks", closing or "And this is the text.", look_of(business))
    except SlideError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    file = io.BytesIO()
    slide.save(file, "JPEG", quality=85)
    return Response(file.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def store_music(file: UploadFile) -> str:
    data = read_upload(file)
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise ReelError(f"{file.filename} is larger than {MAX_UPLOAD_MB} MB.")
    path, url = new_file("m4a")
    convert_music(file.filename, data, path)
    return url


@router.post("/{business_id}/look")
def update_look(
    request: Request,
    business: CurrentBusiness,
    db: Db,
    primary: Annotated[str, Form()],
    dark: Annotated[str, Form()],
    text: Annotated[str, Form()],
    accent: Annotated[str, Form()],
    remove_logo: Annotated[str, Form()] = "",
    logo: Annotated[UploadFile | None, File()] = None,
    remove_music: Annotated[str, Form()] = "",
    music: Annotated[UploadFile | None, File()] = None,
):
    chosen = {"primary": primary, "dark": dark, "text": text, "accent": accent}
    if not all(HEX_COLOUR.fullmatch(value) for value in chosen.values()):
        return show(request, business, "Nothing was saved. A colour looks like #0E6BA8.", 422)
    try:
        url = store_logo(logo.filename, read_upload(logo)) if logo and logo.filename else None
        music_url = store_music(music) if music and music.filename else None
    except (ImageError, ReelError) as error:
        return show(request, business, f"Nothing was saved. {error}", 422)
    profile = business.brand_profile
    profile.colours = profile.colours | chosen
    if url or remove_logo:
        profile.logo = url
    if music_url or remove_music:
        profile.music = music_url
    db.commit()
    return RedirectResponse(f"/clients/{business.id}/look", status_code=303)
