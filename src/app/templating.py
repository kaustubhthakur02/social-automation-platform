"""HTML templates (Django's templates/ folder). Everything shown is escaped automatically.

static/ has the one stylesheet and script that all pages share.
"""

import hashlib
from functools import cache
from pathlib import Path

from fastapi.templating import Jinja2Templates

from app.images import path_of
from app.models import Business
from app.slides import DEFAULT_COLOURS, contrast

STATIC = Path(__file__).parent / "static"
VIOLET = "#6d4dfb"
templates = Jinja2Templates(Path(__file__).parent / "templates")


@cache
def static(name: str) -> str:
    """The address changes with the file, so browsers never show an old one after an update."""
    return f"/static/{name}?v={hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:10]}"


def avatar_of(business: Business) -> dict[str, str | None]:
    """The client's logo on their dark colour, as on the slides, or the first letter on their main colour."""
    profile = business.brand_profile
    colours = DEFAULT_COLOURS | {"primary": VIOLET} | (profile.colours if profile else {})
    logo = profile.logo if profile and path_of(profile.logo) else None
    background = colours["dark" if logo else "primary"]
    rgb = tuple(int(background[n : n + 2], 16) for n in (1, 3, 5))
    ink = "#ffffff" if contrast(rgb, (255, 255, 255)) >= contrast(rgb, (18, 18, 20)) else "#121214"
    return {"logo": logo, "background": background, "ink": ink}


templates.env.globals.update(static=static, avatar_of=avatar_of)
