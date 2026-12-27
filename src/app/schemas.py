"""What the API accepts and returns (DRF serializers)."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from zoneinfo import available_timezones

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints


def _known_timezone(value: str) -> str:
    if value not in available_timezones():
        raise ValueError("Unknown timezone. Use a name like Asia/Kolkata")
    return value


Text = Annotated[str, StringConstraints(strip_whitespace=True)]
Name = Annotated[Text, Field(min_length=1, max_length=200)]
Industry = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=50, examples=["dental"])]
Timezone = Annotated[str, AfterValidator(_known_timezone), Field(examples=["Asia/Kolkata"])]
GoogleId = Annotated[str, Field(max_length=200)]
ApprovalMode = Literal["web", "whatsapp"]
AiLimit = Annotated[Decimal, Field(ge=0, max_digits=10, decimal_places=2)]
Language = Annotated[Text, Field(min_length=1, max_length=50)]
Colour = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$", examples=["#0E6BA8"])]
Logo = Annotated[str, Field(max_length=500)]
# Country code first, digits only, as the WhatsApp API expects
PhoneNumber = Annotated[str, Field(pattern=r"^[1-9]\d{7,14}$", examples=["919000000000"])]
PostingTime = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", examples=["18:30"])]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelled field is an error, not ignored


class BrandProfileCreate(InputModel):
    facts: dict[str, Any] = {}
    services: list[str] = []
    tone: Text = ""
    language: Language = "English"
    closing_line: Text = ""
    hashtags: list[str] = []
    banned_claims: list[str] = []
    colours: dict[str, Colour] = {}
    fonts: dict[str, str] = {}
    logo: Logo | None = None
    style_guide: Text = ""
    extra_instructions: Text = ""
    approver_number: PhoneNumber | None = None
    posting_times: list[PostingTime] = []


class BusinessCreate(InputModel):
    name: Name
    industry: Industry
    timezone: Timezone = "Asia/Kolkata"
    sheet_id: GoogleId | None = None
    drive_folder_id: GoogleId | None = None
    approval_mode: ApprovalMode = "web"
    monthly_ai_limit_usd: AiLimit | None = None
    brand_profile: BrandProfileCreate = Field(default_factory=BrandProfileCreate)


# Updates: every field may be left out. A field without "| None" can't be set to null.
class BrandProfileUpdate(InputModel):
    facts: dict[str, Any] = None
    services: list[str] = None
    tone: Text = None
    language: Language = None
    closing_line: Text = None
    hashtags: list[str] = None
    banned_claims: list[str] = None
    colours: dict[str, Colour] = None
    fonts: dict[str, str] = None
    logo: Logo | None = None
    style_guide: Text = None
    extra_instructions: Text = None
    approver_number: PhoneNumber | None = None
    posting_times: list[PostingTime] = None


class BusinessUpdate(InputModel):
    name: Name = None
    industry: Industry = None
    timezone: Timezone = None
    sheet_id: GoogleId | None = None
    drive_folder_id: GoogleId | None = None
    approval_mode: ApprovalMode = None
    monthly_ai_limit_usd: AiLimit | None = None


class BrandProfileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    facts: dict[str, Any]
    services: list[str]
    tone: str
    language: str
    closing_line: str
    hashtags: list[str]
    banned_claims: list[str]
    colours: dict[str, str]
    fonts: dict[str, str]
    logo: str | None
    style_guide: str
    extra_instructions: str
    approver_number: str | None
    posting_times: list[str]
    updated_at: datetime


class BusinessSummary(BaseModel):
    """One row of the list; the full brand profile is in BusinessRead."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    industry: str
    timezone: str
    sheet_id: str | None
    drive_folder_id: str | None
    approval_mode: str
    monthly_ai_limit_usd: Decimal | None
    created_at: datetime
    updated_at: datetime


class BusinessRead(BusinessSummary):
    brand_profile: BrandProfileRead
