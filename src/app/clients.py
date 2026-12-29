"""Admin pages to add a client and change their details, and what is still missing for each client."""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.businesses import CurrentBusiness
from app.database import get_db
from app.images import path_of
from app.models import BrandProfile, Business
from app.prompts import PACKS
from app.schemas import BusinessCreate
from app.templating import templates

router = APIRouter(prefix="/clients", include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]

INDIA = "Asia/Kolkata"
FACTS = ["phone", "address", "timings", "website", "email"]  # these have their own box; any other fact is a line of text
TEXTS = ["tone", "language", "closing_line", "style_guide", "extra_instructions"]
FIELDS = [
    "name", "industry", "services", *FACTS, "other_facts", *TEXTS, "hashtags", "banned_claims",
    "posting_times", "approver_number", "timezone", "monthly_ai_limit_usd",
]  # fmt: skip
MAX_TEXT = 2000
MESSAGES = {
    "name": "Enter a name of at most 200 characters.",
    "industry": "Choose an industry.",
    "language": "Enter a language, such as English.",
    "timezone": "Choose a timezone from the list, such as Asia/Kolkata.",
    "monthly_ai_limit_usd": "Enter an amount in dollars, such as 5 or 7.50.",
}


class Wrong(ValueError):
    """The message is shown next to the field."""


@dataclass
class Step:
    done: bool
    label: str
    link: str


def setup_of(business: Business) -> list[Step]:
    """What makes this client's posts good and automatic. Nothing here is required to add a post."""
    profile, address = business.brand_profile, f"/clients/{business.id}"
    return [
        Step(bool(profile.services), "Services", f"{address}/edit"),
        Step(bool(profile.approver_number), "Approver's WhatsApp number", f"{address}/edit"),
        Step(path_of(profile.logo) is not None and bool(profile.colours), "Logo and colours", f"{address}/look"),
        Step(bool(business.drive_folder_id), "Photo folder", f"{address}/folder"),
        Step(bool(business.accounts), "Instagram and Facebook", f"{address}/accounts"),
    ]


def industries(current: str = "") -> list[tuple[str, str]]:
    """Only the ones we have rules for: without a pack, the AI can't write."""
    found = {}
    for folder in sorted(PACKS.iterdir()):
        if (folder / "rules.txt").is_file():
            first = (folder / "rules.txt").read_text().splitlines()[0]
            label = first.removeprefix("Industry:").strip(" .")
            found[folder.name] = label[:1].upper() + label[1:]
    if current and current not in found:
        found[current] = f"{current} (the AI can't write for it yet)"
    return list(found.items())


# From the form to what we save


def lines(text: str) -> list[str]:
    """One item per line, without empty lines and repeats."""
    return list(dict.fromkeys(line for part in text.splitlines() if (line := " ".join(part.split()))))


def as_text(fact: Any) -> str:
    """On one line, as the form shows it."""
    return " ".join(("; ".join(map(str, fact)) if isinstance(fact, list) else str(fact)).split())


def read_phone(text: str, timezone: str) -> str:
    """Digits with the country code. "" when empty."""
    if not text:
        return ""
    digits = re.sub(r"[\s().-]", "", text)
    international = digits.startswith(("+", "00"))
    digits = digits.removeprefix("+")
    if not (digits.isascii() and digits.isdigit()):
        raise Wrong("Use only digits, spaces and a + at the start.")
    digits = digits.lstrip("0")
    if timezone == INDIA and (not international or digits.startswith("91")):
        local = digits[2:] if len(digits) > 10 and digits.startswith("91") else digits
        if len(local) != 10:
            raise Wrong(f"An Indian number has 10 digits, and this one has {len(local)}. Check it.")
        return f"91{local}"
    if not 8 <= len(digits) <= 15:
        raise Wrong("Start with the country code, for example +91 98765 43210.")
    return digits


def read_times(text: str) -> list[str]:
    """ "10:00, 6:30 pm" becomes ["10:00", "18:30"]."""
    times = set()
    for part in filter(None, (part.strip() for part in re.split(r"[,;\n]", text))):
        compact = part.upper().replace(" ", "").replace(".", ":")
        for shape in ("%H:%M", "%I:%M%p", "%I%p"):
            try:
                times.add(datetime.strptime(compact, shape).strftime("%H:%M"))
                break
            except ValueError:
                continue
        else:
            raise Wrong(f'"{part[:30]}" is not a time. Write them like this: 10:00, 18:30')
    return sorted(times)


def fact_name(name: str) -> str:
    return "_".join(name.lower().replace("_", " ").split())


def read_facts(form: dict[str, str], old: dict[str, Any]) -> dict[str, Any]:
    """A fact that wasn't changed keeps its old value, also when it is a list from the API page."""
    typed = {name: form[name] for name in FACTS if form[name]}
    names = {fact_name(name): name for name in old}  # as they were written on the API page
    for line in lines(form["other_facts"]):
        name, colon, value = line.partition(":")
        name = fact_name(name)
        name = names.get(name, name)
        if not colon or not name or not value.strip():
            raise Wrong('Write each fact on its own line, like this: "Parking: free, behind the building"')
        if name in ("name", "services", *FACTS):
            raise Wrong(f'"{name.capitalize()}" has its own box above.')
        if name in typed:
            raise Wrong(f'"{name}" is there twice.')
        typed[name] = value.strip()
    kept = {name: value for name, value in old.items() if not as_text(value)}  # empty ones aren't shown in the form
    return kept | {name: old[name] if name in old and as_text(old[name]) == as_text(value) else value for name, value in typed.items()}


def check_form(form: dict[str, str], db: Session, business: Business | None) -> tuple[BusinessCreate | None, dict[str, str]]:
    """The checked values, or the errors by field."""
    errors = {name: f"Use at most {MAX_TEXT} characters." for name, value in form.items() if len(value) > MAX_TEXT}
    old = business.brand_profile.facts if business else {}

    def read(name: str, reader, *details):
        try:
            return reader(form[name], *details)
        except Wrong as error:
            errors.setdefault(name, str(error))

    facts: dict[str, Any] = {}
    try:
        facts = read_facts(form, old)
    except Wrong as error:
        errors.setdefault("other_facts", str(error))
    if form["phone"] and form["phone"] != as_text(old.get("phone", "")) and not re.sub(r"\D", "", form["phone"]).startswith(("1800", "1860")):
        read("phone", read_phone, form["timezone"])  # only a check: slides show it as it was typed
    profile = {name: form[name] for name in TEXTS} | {
        "facts": facts,
        "services": lines(form["services"]),
        "hashtags": list(dict.fromkeys(f"#{tag.lstrip('#')}" for tag in re.split(r"[\s,]+", form["hashtags"]) if tag.strip("#"))),
        "banned_claims": lines(form["banned_claims"]),
        "posting_times": read("posting_times", read_times),
        "approver_number": read("approver_number", read_phone, form["timezone"]) or None,
    }
    data = {name: form[name] for name in ("name", "industry", "timezone")}
    data |= {"monthly_ai_limit_usd": form["monthly_ai_limit_usd"] or None, "brand_profile": profile}
    if data["industry"] not in dict(industries(business.industry if business else "")):
        errors["industry"] = MESSAGES["industry"]

    same = select(Business.id).where(func.lower(Business.name) == form["name"].lower())
    if db.scalar(same.where(Business.id != business.id) if business else same):
        errors["name"] = "You already have a client with this name."
    try:
        values = BusinessCreate.model_validate(data)
    except ValidationError as problem:
        for error in problem.errors():
            name = next(part for part in reversed(error["loc"]) if part in FIELDS)
            errors.setdefault(name, MESSAGES.get(name, "Check this."))
        values = None
    return (None if errors else values), errors


def form_of(business: Business) -> dict[str, str]:
    profile, facts = business.brand_profile, business.brand_profile.facts
    form = {name: as_text(facts.get(name) or "") for name in FACTS} | {name: getattr(profile, name) for name in TEXTS}
    others = [f"{name.replace('_', ' ')}: {as_text(value)}" for name, value in facts.items() if name not in FACTS and as_text(value)]
    return form | {
        "name": business.name,
        "industry": business.industry,
        "timezone": business.timezone,
        "monthly_ai_limit_usd": "" if business.monthly_ai_limit_usd is None else str(business.monthly_ai_limit_usd),
        "other_facts": "\n".join(others),
        "services": "\n".join(profile.services),
        "hashtags": " ".join(profile.hashtags),
        "banned_claims": "\n".join(profile.banned_claims),
        "posting_times": ", ".join(profile.posting_times),
        "approver_number": f"+{profile.approver_number}" if profile.approver_number else "",
    }


async def typed(request: Request) -> dict[str, str]:
    form = await request.form()
    values = {name: form.get(name) for name in FIELDS}
    # Browsers send line breaks as \r\n
    return {name: value.replace("\r\n", "\n").strip() if isinstance(value, str) else "" for name, value in values.items()}


Typed = Annotated[dict[str, str], Depends(typed)]


def show(request: Request, form: dict[str, str], business: Business | None = None, errors: dict | None = None):
    context = {
        "form": form,
        "business": business,
        "errors": errors or {},
        "industries": industries(business.industry if business else ""),
        "timezones": sorted(available_timezones()),
        "max_text": MAX_TEXT,
    }
    return templates.TemplateResponse(request, "client_form.html", context, status_code=422 if errors else 200)


@router.get("")
def list_clients(request: Request, db: Db):
    businesses = db.scalars(select(Business).order_by(Business.name, Business.id)).all()
    rows = [(business, [step for step in setup_of(business) if not step.done]) for business in businesses]
    return templates.TemplateResponse(request, "client_list.html", {"rows": rows})


@router.get("/new")
def new_client(request: Request):
    return show(request, {"timezone": INDIA, "language": "English"})


@router.post("/new")
def create_client(request: Request, db: Db, form: Typed):
    values, errors = check_form(form, db, None)
    if values is None:
        return show(request, form, errors=errors)
    business = Business(
        **values.model_dump(exclude={"brand_profile"}), brand_profile=BrandProfile(**values.brand_profile.model_dump())
    )
    db.add(business)
    db.commit()
    return RedirectResponse(f"/clients#client-{business.id}", status_code=303)


@router.get("/{business_id}/edit")
def edit_client(request: Request, business: CurrentBusiness):
    return show(request, form_of(business), business)


@router.post("/{business_id}/edit")
def update_client(request: Request, business: CurrentBusiness, db: Db, form: Typed):
    """Changes only what is in the form: never the logo, colours, music, Drive folder or login."""
    values, errors = check_form(form, db, business)
    if values is None:
        return show(request, form, business, errors)
    for name in ("name", "industry", "timezone", "monthly_ai_limit_usd"):
        setattr(business, name, getattr(values, name))
    for name in ("facts", "services", "hashtags", "banned_claims", "posting_times", "approver_number", *TEXTS):
        setattr(business.brand_profile, name, getattr(values.brand_profile, name))
    db.commit()
    return RedirectResponse(f"/clients#client-{business.id}", status_code=303)
